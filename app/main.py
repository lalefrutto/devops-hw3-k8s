"""Hello k3s: a small FastAPI service backed by a CloudNativePG cluster.

Writes go to the primary (DATABASE_URL -> <cluster>-rw service), reads go to the
replicas (DATABASE_RO_URL -> <cluster>-ro service). The page shows which pod / node
served the request and which Postgres instance answered the read.
"""

import os
import socket
import time
from contextlib import asynccontextmanager
from html import escape

import psycopg
from fastapi import FastAPI, Response
from fastapi.responses import HTMLResponse

POD = os.getenv("POD_NAME", socket.gethostname())
NODE = os.getenv("NODE_NAME", "local")
VERSION = os.getenv("APP_VERSION", "dev")


def rw_url() -> str:
    return os.environ["DATABASE_URL"]


def ro_url() -> str:
    return os.getenv("DATABASE_RO_URL") or rw_url()


def connect(url: str) -> psycopg.Connection:
    return psycopg.connect(url, connect_timeout=3, autocommit=True)


def init_db(attempts: int = 30, delay: float = 2.0) -> None:
    """Creates the table; waits for the primary instead of crashing while the DB cluster is still starting."""
    for attempt in range(1, attempts + 1):
        try:
            _create_schema()
            return
        except psycopg.OperationalError as e:
            if attempt == attempts:
                raise
            print(f"database not ready ({attempt}/{attempts}): {str(e).splitlines()[0]}", flush=True)
            time.sleep(delay)


def _create_schema() -> None:
    with connect(rw_url()) as conn:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS visits ("
            " id bigserial PRIMARY KEY,"
            " visited_at timestamptz NOT NULL DEFAULT now(),"
            " pod text NOT NULL,"
            " node text NOT NULL)"
        )


def register_visit() -> None:
    with connect(rw_url()) as conn:
        conn.execute("INSERT INTO visits (pod, node) VALUES (%s, %s)", (POD, NODE))


def read_stats() -> dict:
    """Read path: served by a replica through the -ro service."""
    with connect(ro_url()) as conn:
        server, in_recovery = conn.execute(
            "SELECT inet_server_addr()::text, pg_is_in_recovery()"
        ).fetchone()
        total = conn.execute("SELECT count(*) FROM visits").fetchone()[0]
        by_pod = conn.execute(
            "SELECT pod, count(*) FROM visits GROUP BY pod ORDER BY 2 DESC LIMIT 10"
        ).fetchall()
    return {
        "total_visits": total,
        "visits_by_pod": dict(by_pod),
        "read_from": {"server": server, "role": "replica" if in_recovery else "primary"},
    }


@asynccontextmanager
async def lifespan(_: FastAPI):
    init_db()
    yield


app = FastAPI(title="hello-k3s", version=VERSION, lifespan=lifespan)


@app.get("/healthz")
def healthz() -> dict:
    """Liveness: the process is alive (does not touch the DB on purpose)."""
    return {"status": "ok"}


@app.get("/readyz")
def readyz(response: Response) -> dict:
    """Readiness: the pod gets traffic only while the primary is reachable."""
    try:
        with connect(rw_url()) as conn:
            conn.execute("SELECT 1")
    except psycopg.Error as e:
        response.status_code = 503
        return {"status": "not ready", "error": str(e).splitlines()[0]}
    return {"status": "ready"}


@app.get("/api/info")
def info() -> dict:
    register_visit()
    return {"pod": POD, "node": NODE, "version": VERSION, **read_stats()}


@app.get("/", response_class=HTMLResponse)
def index() -> str:
    data = info()
    rows = "".join(
        f"<tr><td>{escape(pod)}</td><td>{count}</td></tr>" for pod, count in data["visits_by_pod"].items()
    )
    return f"""<!doctype html>
<html lang="ru"><head><meta charset="utf-8"><title>Hello k3s</title>
<style>
 body {{ font-family: system-ui, sans-serif; background:#0f172a; color:#e2e8f0; display:grid; place-items:center; min-height:100vh; margin:0 }}
 main {{ background:#1e293b; padding:2rem 2.5rem; border-radius:16px; min-width:460px }}
 h1 {{ color:#38bdf8; margin-top:0 }} b {{ color:#fbbf24 }}
 table {{ width:100%; border-collapse:collapse }} td {{ padding:.3rem; border-bottom:1px solid #334155 }}
</style></head>
<body><main>
 <h1>Привет из k3s!</h1>
 <p>Ответил под <b>{escape(data['pod'])}</b> на ноде <b>{escape(data['node'])}</b> (версия {escape(data['version'])})</p>
 <p>Чтение из Postgres: <b>{escape(data['read_from']['role'])}</b> {escape(str(data['read_from']['server']))}</p>
 <p>Всего посещений: <b>{data['total_visits']}</b> — обновите страницу, ответят разные поды</p>
 <table><tr><td>под</td><td>запросов</td></tr>{rows}</table>
</main></body></html>"""
