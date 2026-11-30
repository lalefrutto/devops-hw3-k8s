{{- define "s3.labels" -}}
app.kubernetes.io/name: s3-storage
app.kubernetes.io/instance: {{ .Release.Name }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
helm.sh/chart: {{ .Chart.Name }}-{{ .Chart.Version }}
{{- end }}

{{- define "s3.selector" -}}
app.kubernetes.io/name: s3-storage
app.kubernetes.io/instance: {{ .Release.Name }}
{{- end }}
