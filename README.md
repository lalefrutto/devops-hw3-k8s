# ДЗ 3 — k3s + CloudNativePG + бэкапы + Helm

FastAPI-приложение в нескольких экземплярах на **k3s-кластере из 3 нод**, база — **PostgreSQL под управлением CloudNativePG**
(1 primary + 2 реплики), **непрерывные бэкапы в S3**, всё ставится **Helm**-чартами.

| Требование | Как сделано |
|---|---|
| k3s | 3 ВМ Ubuntu 24.04 (Hyper-V/Multipass): `k3s-server` (control-plane) + `k3s-agent-1`, `k3s-agent-2`, k3s v1.37.2 |
| CNPG: мастер и реплики | `Cluster hello-db`, `instances: 3` → 1 primary + 2 streaming-реплики, по одной на ноду |
| Бэкапы | плагин **Barman Cloud**: непрерывный архив WAL + базовые бэкапы в S3 (RustFS), `ScheduledBackup` каждый час, retention 7 дней; проверено восстановление на момент времени (PITR) |
| Helm | операторы (cert-manager, CloudNativePG, плагин Barman Cloud) — официальные чарты; приложение, БД и бэкапы — **свой чарт** [charts/hello-app](charts/hello-app), S3 — свой чарт [charts/s3-storage](charts/s3-storage) |
| Несколько инстансов | `Deployment` с 3 репликами + HPA (3–6 по CPU) + PDB (`minAvailable: 2`) + распределение подов по нодам |

## Архитектура

```mermaid
flowchart TB
    user([браузер]) -- "hello.10.97.0.62.sslip.io" --> traefik["Traefik Ingress<br/>(встроен в k3s)"]
    traefik --> svc[Service hello]
    svc --> p1[pod hello] & p2[pod hello] & p3[pod hello]
    subgraph cnpg["CNPG Cluster hello-db"]
        primary[("hello-db-N<br/>primary")]
        r1[("replica")]
        r2[("replica")]
        primary -- streaming replication --> r1 & r2
    end
    p1 & p2 & p3 -- "запись: hello-db-rw" --> primary
    p1 & p2 & p3 -- "чтение: hello-db-ro" --> r1 & r2
    primary -- "WAL + base backups<br/>(sidecar плагина Barman Cloud)" --> s3[("S3: RustFS<br/>bucket backups")]
    op["CNPG operator +<br/>Barman Cloud plugin"] -. "управляет, делает failover" .-> cnpg
```

Сервисы, которые создаёт CNPG: `hello-db-rw` (всегда указывает на текущий primary), `hello-db-ro` (только реплики),
`hello-db-r` (любой инстанс). Приложение пишет через `-rw`, читает через `-ro` — на странице видно, какой под ответил и
с какой реплики прочитаны данные.

## Структура репозитория

```
app/                         FastAPI: /, /api/info, /healthz (liveness), /readyz (readiness)
.github/workflows/image.yml  сборка образа -> ghcr.io/lalefrutto/devops-hw3-k8s:<sha>
infra/cloud-init.yaml        настройка ВМ (DNS-over-TLS, см. «Проблемы»)
infra/create-cluster.ps1     3 ВМ + установка k3s (server + 2 agents) + kubeconfig
infra/install-operators.ps1  helm: cert-manager, cloudnative-pg, plugin-barman-cloud
charts/s3-storage/           свой чарт: RustFS (S3) + Secret с ключами + Job создания бакета
charts/hello-app/            свой чарт: Deployment, Service, Ingress, HPA, PDB,
                             CNPG Cluster, ObjectStore, ScheduledBackup, (опционально) restore-кластер
manifests/                   разовые операции: бэкап по требованию, просмотр бакета
```

## Как развернуть

```powershell
# 1. кластер (ВМ + k3s)
powershell -ExecutionPolicy Bypass -File infra\create-cluster.ps1
$env:KUBECONFIG = "$PWD\k3s.kubeconfig"
# (на этом ПК системный прокси VPN: API кластера нужно пустить мимо него)
$env:NO_PROXY = "$env:NO_PROXY,10.97.0.0/16"

# 2. операторы
powershell -ExecutionPolicy Bypass -File infra\install-operators.ps1

# 3. S3 и приложение с БД
helm upgrade --install s3-storage charts/s3-storage -n hello --create-namespace --wait
helm upgrade --install hello charts/hello-app -n hello --set image.tag=<sha> --set ingress.host=hello.<server-ip>.sslip.io
```

## Чарт `hello-app`: что внутри и зачем

| Ресурс | Зачем |
|---|---|
| `Deployment` (3 реплики) | несколько инстансов; `topologySpreadConstraints` раскидывает их по нодам; rolling update с `maxUnavailable: 0` |
| `startupProbe` / `livenessProbe` / `readinessProbe` | пока приложение ждёт БД — его не перезапускают; трафик идёт только на поды, у которых есть связь с primary |
| `HorizontalPodAutoscaler` | 3–6 подов по CPU (metrics-server встроен в k3s) |
| `PodDisruptionBudget` | при `kubectl drain` ноды минимум 2 пода продолжают работать |
| `Ingress` (Traefik) | доступ снаружи по `hello.<ip>.sslip.io` |
| `Cluster` (CNPG) | 3 инстанса Postgres, `enablePodAntiAffinity` — по одному на ноду; логин/пароль приложения CNPG кладёт в Secret `hello-db-app`, приложение берёт `uri` оттуда |
| `ObjectStore` (Barman Cloud) | куда и как бэкапить: `s3://backups/`, endpoint RustFS, ключи из Secret `s3-creds`, gzip, retention `7d` |
| `ScheduledBackup` | базовый бэкап каждый час (`0 0 * * * *`, у CNPG cron с секундами) + один сразу (`immediate: true`) |
| `Cluster hello-db-restored` (если `restore.enabled=true`) | новый кластер, поднятый из бэкапа (`bootstrap.recovery`), опционально на момент времени `restore.targetTime` |

Значения по умолчанию — в [values.yaml](charts/hello-app/values.yaml).

## Как работают бэкапы

- **WAL-архив (непрерывно).** Плагин работает sidecar-контейнером в поде Postgres и отправляет в S3 каждый
  заполненный WAL-сегмент (журнал всех изменений). Условие кластера `ContinuousArchiving=True`.
- **Базовый бэкап (по расписанию).** Полная копия данных (`data.tar.gz`) — снимается с реплики/primary без остановки.
- **Восстановление = базовый бэкап + проигрывание WAL** до нужной точки. Поэтому можно восстановиться не только
  «на момент бэкапа», а на любую секунду между первым бэкапом и последним заархивированным WAL (**PITR**).

Содержимое бакета после первого бэкапа:

```
hello-db/base/<backup-id>/data.tar.gz            4.1 MiB   базовый бэкап
hello-db/wals/<timeline>/000000010000000000000001.gz        WAL-сегменты (gzip)
...
Total Objects: 13
```

## Проверки, которые сделаны

### 1. Несколько инстансов и чтение с реплик

```
$ for i in 1..6: curl http://hello.10.97.0.62.sslip.io/api/info
hello-5976d5b9c5-9qktj @ k3s-server  | read from replica 10.42.3.88  | total 1
hello-5976d5b9c5-dj2pz @ k3s-server  | read from replica 10.42.3.88  | total 2
hello-5976d5b9c5-88k4f @ k3s-agent-2 | read from replica 10.42.1.105 | total 3
...
```
Запросы обслуживают разные поды, чтение идёт с двух разных реплик, запись — в primary (счётчик растёт у всех одинаково).

### 2. Failover: удалили primary

```
primary before: hello-db-1
07:46:44 deleting primary pod hello-db-1
primary after: hello-db-2
requests: 120, non-200: 3   (первая ошибка 07:46:45.6, последняя 07:46:49.8)
hello-db-1   replica   ← старый primary вернулся уже репликой
hello-db-2   primary
hello-db-3   replica
```
Оператор сам повысил реплику до primary, сервис `hello-db-rw` переключился на неё, приложение потеряло ~4 секунды
(3 запроса из 120 за минуту) и продолжило работать без перезапуска.

### 3. Восстановление из бэкапа на момент времени (PITR)

1. Сделан бэкап по требованию: `kubectl -n hello create -f manifests/backup-now.yaml` → `completed`.
2. Запомнили время T1 = `2026-11-30 04:48:29+00`, в таблице `visits` было **128** строк.
3. Добавили ещё 10 строк (в основном кластере стало **138**).
4. `helm upgrade hello charts/hello-app -n hello --reuse-values --set restore.enabled=true --set-string "restore.targetTime=2026-11-30 04:48:29+00"`
5. Новый кластер `hello-db-restored` поднялся за ~70 с: в нём **128** строк, последняя запись `04:48:27` — ровно состояние на T1.

## Проблемы, с которыми столкнулся

- **DNS на ВМ.** Обычный DNS по UDP из ВМ на этом ПК (NAT Hyper-V + VPN-клиент на Windows) теряет часть запросов:
  поды висели в `ContainerCreating` с `lookup registry-1.docker.io: Try again`, cert-manager не стартовал,
  а из-за него и плагин Barman (ему нужны TLS-сертификаты). Решение — systemd-resolved только через
  **DNS-over-TLS** (TCP 853) — 25 из 25 запросов без ошибок; прописано в [infra/cloud-init.yaml](infra/cloud-init.yaml).
- **MinIO больше не публикует образы** (Docker Hub/Quay отдают «access denied»), поэтому S3 — **RustFS**
  (S3-совместимый, те же ключи доступа, порт 9000).
- **Падение пода приложения при старте**: приложение открывает порт только после создания таблицы, а БД ещё
  поднималась → liveness-проба убивала контейнер (exit 137). Исправлено: приложение ждёт БД с повторами, в чарте
  `startupProbe`.
- **kubectl с Windows** шёл через системный прокси (`HTTPS_PROXY`) → `TLS handshake timeout`; сеть ВМ добавлена в `NO_PROXY`.
- Встроенный `barmanObjectStore` в CNPG объявлен устаревшим — используется плагин Barman Cloud (CRD `ObjectStore`),
  как рекомендует документация CNPG.

## Шпаргалка к защите

- **Что такое оператор?** Контроллер, который знает, как эксплуатировать конкретное ПО. Мы описываем желаемое
  состояние (`Cluster` с 3 инстансами), оператор создаёт поды/PVC/сервисы/секреты, настраивает репликацию,
  следит за здоровьем и делает failover.
- **Как CNPG делает failover?** Оператор видит, что primary недоступен, выбирает реплику с наименьшим отставанием,
  повышает её и переключает сервис `-rw`. Старый primary, вернувшись, пересинхронизируется (pg_rewind) и становится репликой.
- **Почему реплики не через Deployment/StatefulSet?** CNPG сам управляет подами и PVC: ему нужно знать роль каждого
  инстанса (primary/replica), а StatefulSet ролей не различает.
- **Зачем и WAL, и базовые бэкапы?** Базовый бэкап — точка старта, WAL — все изменения после неё. Только вместе они дают
  восстановление на любой момент, а не только на момент бэкапа.
- **Зачем cert-manager?** Плагин Barman Cloud общается с оператором CNPG по gRPC с mTLS; сертификаты выпускает cert-manager.
- **Что даёт Helm?** Шаблоны + значения: одна и та же установка параметризуется (`--set ingress.host=...`,
  `restore.enabled=true`), есть история релизов и откат (`helm rollback hello <revision>`).
- **k3s vs minikube?** k3s — облегчённый, но полноценный дистрибутив Kubernetes для продакшена/edge (один бинарник,
  встроены Traefik, local-path storage, metrics-server, servicelb), работает на нескольких реальных нодах.
  minikube — локальная однонодовая песочница для разработки.
