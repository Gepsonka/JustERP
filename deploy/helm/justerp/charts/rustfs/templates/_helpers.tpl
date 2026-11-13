{{/* Subchart fullname: release-scoped, distinct from the parent release. */}}
{{- define "rustfs.fullname" -}}
{{- printf "%s-%s" .Release.Name "rustfs" | trunc 63 | trimSuffix "-" -}}
{{- end -}}
