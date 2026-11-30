{{- define "hello.labels" -}}
app.kubernetes.io/name: hello-app
app.kubernetes.io/instance: {{ .Release.Name }}
app.kubernetes.io/version: {{ .Values.image.tag | quote }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
helm.sh/chart: {{ .Chart.Name }}-{{ .Chart.Version }}
{{- end }}

{{- define "hello.selector" -}}
app.kubernetes.io/name: hello-app
app.kubernetes.io/instance: {{ .Release.Name }}
{{- end }}
