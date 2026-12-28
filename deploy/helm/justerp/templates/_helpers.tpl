{{/*
Shared helpers for the justerp chart.
*/}}

{{- define "justerp.name" -}}
{{- default .Chart.Name .Values.nameOverride | trunc 63 | trimSuffix "-" -}}
{{- end -}}

{{- define "justerp.fullname" -}}
{{- if .Values.fullnameOverride -}}
{{- .Values.fullnameOverride | trunc 63 | trimSuffix "-" -}}
{{- else -}}
{{- $name := default .Chart.Name .Values.nameOverride -}}
{{- if contains $name .Release.Name -}}
{{- .Release.Name | trunc 63 | trimSuffix "-" -}}
{{- else -}}
{{- printf "%s-%s" .Release.Name $name | trunc 63 | trimSuffix "-" -}}
{{- end -}}
{{- end -}}
{{- end -}}

{{- define "justerp.chart" -}}
{{- printf "%s-%s" .Chart.Name .Chart.Version | replace "+" "_" | trunc 63 | trimSuffix "-" -}}
{{- end -}}

{{- define "justerp.selectorLabels" -}}
app.kubernetes.io/name: {{ include "justerp.name" . }}
app.kubernetes.io/instance: {{ .Release.Name }}
{{- end -}}

{{- define "justerp.labels" -}}
helm.sh/chart: {{ include "justerp.chart" . }}
{{ include "justerp.selectorLabels" . }}
{{- if .Chart.AppVersion }}
app.kubernetes.io/version: {{ .Chart.AppVersion | quote }}
{{- end }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
distribution.justerp.io/name: {{ .Values.distribution.name | quote }}
distribution.justerp.io/version: {{ .Values.distribution.version | quote }}
{{- end -}}

{{- define "justerp.serviceAccountName" -}}
{{- if .Values.serviceAccount.create -}}
{{- default (include "justerp.fullname" .) .Values.serviceAccount.name -}}
{{- else -}}
{{- default "default" .Values.serviceAccount.name -}}
{{- end -}}
{{- end -}}

{{- define "justerp.backendImage" -}}
{{- printf "%s:%s" .Values.backend.repository (.Values.backend.tag | toString) -}}
{{- end -}}

{{- define "justerp.webImage" -}}
{{- printf "%s:%s" .Values.web.repository (.Values.web.tag | toString) -}}
{{- end -}}

{{- define "justerp.authImage" -}}
{{- printf "%s:%s" .Values.auth.repository (.Values.auth.tag | toString) -}}
{{- end -}}

{{/*
Public URL users open: `publicUrl`, else the first ingress host (https
when the ingress has TLS). Required: the sidecar issues tokens for
`<publicUrl>/auth` and links emails to it, so an empty one fails the render.
*/}}
{{- define "justerp.publicUrl" -}}
{{- $url := "" -}}
{{- if .Values.publicUrl -}}
{{- $url = .Values.publicUrl | trimSuffix "/" -}}
{{- else if and .Values.ingress.enabled .Values.ingress.hosts -}}
{{- $scheme := ternary "https" "http" (not (empty .Values.ingress.tls)) -}}
{{- $url = printf "%s://%s" $scheme (index .Values.ingress.hosts 0).host -}}
{{- end -}}
{{- required "set publicUrl (or enable the ingress with a host): the auth sidecar issues tokens for <publicUrl>/auth" $url -}}
{{- end -}}

{{/* In-cluster base URLs of the sidecar's public and internal listeners. */}}
{{- define "justerp.authPublicService" -}}
{{- printf "http://%s-auth:%v" (include "justerp.fullname" .) .Values.service.auth.port -}}
{{- end -}}

{{- define "justerp.authInternalService" -}}
{{- printf "http://%s-auth-internal:%v" (include "justerp.fullname" .) .Values.service.auth.internalPort -}}
{{- end -}}

{{/* In-cluster base URL of the api's internal listener (the sidecar's token-claims source). */}}
{{- define "justerp.apiInternalService" -}}
{{- printf "http://%s-api-internal:%v" (include "justerp.fullname" .) .Values.service.api.internalPort -}}
{{- end -}}

{{/* The mail relay, for the auth sidecar and for the workers (notifications). */}}
{{- define "justerp.mailRelay" -}}
{{- with .Values.auth.smtp }}
{{- if .host }}
- name: JUSTERP_SMTP_HOST
  value: {{ .host | quote }}
- name: JUSTERP_SMTP_PORT
  value: {{ .port | quote }}
- name: JUSTERP_SMTP_USE_STARTTLS
  value: {{ .useStartTls | quote }}
{{- if .fromAddress }}
- name: JUSTERP_SMTP_FROM_ADDRESS
  value: {{ .fromAddress | quote }}
{{- end }}
{{- end }}
{{- end }}
{{- end -}}

{{/*
S3 endpoint: the RustFS subchart service when enabled and no external
endpoint is set, otherwise the external endpoint from values.
*/}}
{{- define "justerp.s3endpoint" -}}
{{- if and .Values.rustfs.enabled (eq (.Values.s3.endpointUrl | toString) "") -}}
{{- printf "http://%s-rustfs:9000" (include "justerp.fullname" .) -}}
{{- else -}}
{{- .Values.s3.endpointUrl -}}
{{- end -}}
{{- end -}}

{{/*
WORKER_QUEUES must be JSON: pydantic-settings rejects bare (`default`) and
comma-separated (`default,long`) values for tuple fields.
*/}}
{{- define "justerp.workerQueues" -}}
{{- .queues | toJson | quote -}}
{{- end -}}
