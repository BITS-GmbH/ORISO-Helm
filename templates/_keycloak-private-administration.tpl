{{/*
Public edge only. The explicit master token route must outrank the general
realm token limiter and its exempt-client routes. Both controllers derive
priority from the length of the path. Keep the two controllers in sync.
Match optional realm parameters within their segment, just as the public
token rule accepts them. Never match a different realm with a common prefix.
*/}}
{{- define "oriso.keycloakPrivatePaths" -}}
{{- $private := dig "privateAdministration" false .Values.global.keycloak -}}
{{- if not (kindIs "bool" $private) -}}
{{- fail "global.keycloak.privateAdministration must be a boolean" -}}
{{- end -}}
{{- if $private -}}
{{- if eq (lower (trim .Values.global.keycloak.realm)) "master" -}}
{{- fail "global.keycloak.privateAdministration requires an application realm other than master" -}}
{{- end -}}
{{- list "/auth/admin(/|;|$)" "/auth/realms/master(/|;|$)" "/auth/realms/master(;[^/]*)?/protocol/openid-connect/token/?(;.*)?$" | toJson -}}
{{- else -}}
[]
{{- end -}}
{{- end -}}
