{{/*
Render one complete OCI image reference, failing the render when the value is
empty.

The name is historical and overstates what this does: it does NOT require a
digest. The digest-only gate was removed together with the deferred MatrixRTC
cutover contract, and the digest requirement is enforced only by
scripts/cutover-release-preflight.py, not by a plain `helm upgrade`.
*/}}
{{- define "oriso.immutableImage" -}}
{{- $valueName := index . 0 -}}
{{- required (printf "%s must be set" $valueName) (index . 1) -}}
{{- end -}}

{{/*
Image reference that must carry a registry digest (Helm#289), e.g.
"repo:v1.2.3@sha256:<64 hex>". The tag is optional and kept for people; the
kubelet pulls by the digest, so a re-pushed tag cannot change the image.
*/}}
{{- define "oriso.digestPinnedImage" -}}
{{- $valueName := index . 0 -}}
{{- $image := required (printf "%s must be set" $valueName) (index . 1) | toString -}}
{{- if not (regexMatch "^[a-z0-9][^@[:space:]]*[^@:/[:space:]]@sha256:[0-9a-f]{64}$" $image) -}}
{{- fail (printf "%s must be pinned by digest, e.g. repo:v1.2.3@sha256:<64 hex>; got %q. Resolve the tag's digest from the registry and append it." $valueName $image) -}}
{{- end -}}
{{- $image -}}
{{- end -}}

{{/* Name of the private Service for the upstream MatrixRTC authorization deployment. */}}
{{- define "oriso.matrixrtcAuthorizationServiceName" -}}
matrixrtc-authorization-service
{{- end -}}

{{/* Mandatory installation identity shared by UserService and Keycloak. */}}
{{- define "oriso.emailBrandingName" -}}
{{- $name := toString (.Values.global.emailBrandingName | default "") | trim -}}
{{- required "global.emailBrandingName is required: configure this installation's product name; no default exists" $name -}}
{{- end -}}

{{- define "oriso.emailLegalOrganisationName" -}}
{{- $name := toString (.Values.global.emailLegalOrganisationName | default "") | trim -}}
{{- required "global.emailLegalOrganisationName is required: configure this installation's separate legal organisation name; do not use the product name as a fallback" $name -}}
{{- end -}}

{{/*
Public URLs (ORISO-Helm#366): every public URL is derived from
global.domainName or given explicitly, and both are validated here, so a
missing or placeholder value fails the install instead of shipping links to
another host. These helpers are shared with the subcharts.
*/}}
{{/*
Placeholder check, aligned with the UserService startup validator: template
markers anywhere in the value, and reserved example hosts (RFC 2606/6761:
example.com/.org/.net/.test and their subdomains, any *.invalid) as host.
Usage: include "oriso.rejectUrlPlaceholder" (list "name" $value $host)
*/}}
{{- define "oriso.rejectUrlPlaceholder" -}}
{{- $name := index . 0 -}}
{{- $value := index . 1 -}}
{{- $host := lower (regexReplaceAll ":[0-9]*$" (index . 2) "") -}}
{{- range $marker := list "your-domain" "changeme" "todo-set" -}}
{{- if contains $marker (lower $value) -}}
{{- fail (printf "%s is still a placeholder (%q contains %q). Set the real public value for this environment." $name $value $marker) -}}
{{- end -}}
{{- end -}}
{{- range $reserved := list "example.com" "example.org" "example.net" "example.test" -}}
{{- if or (eq $host $reserved) (hasSuffix (printf ".%s" $reserved) $host) -}}
{{- fail (printf "%s points at the reserved example host %q, which is a placeholder. Set the real public value for this environment." $name $host) -}}
{{- end -}}
{{- end -}}
{{- if or (eq $host "invalid") (hasSuffix ".invalid" $host) -}}
{{- fail (printf "%s points at the reserved .invalid host %q, which is a placeholder. Set the real public value for this environment." $name $host) -}}
{{- end -}}
{{/* Browsers normalize shortened, octal, hex and integer IPv4 forms. Accept only
     canonical dotted decimal here so aliases such as 127.1 cannot bypass the
     loopback check while ordinary public IPv4 addresses remain valid. */}}
{{- if regexMatch "(?i)^(0x[0-9a-f]+|[0-9]+)(\\.(0x[0-9a-f]+|[0-9]+))*$" $host -}}
{{- $parts := splitList "." $host -}}
{{- if ne (len $parts) 4 -}}
{{- fail (printf "%s has an ambiguous numeric host %q. Use a DNS name or canonical dotted-decimal IPv4 address." $name $host) -}}
{{- end -}}
{{- range $part := $parts -}}
{{- if or (not (regexMatch "^(0|[1-9][0-9]{0,2})$" $part)) (gt (atoi $part) 255) -}}
{{- fail (printf "%s has an ambiguous numeric host %q. Use a DNS name or canonical dotted-decimal IPv4 address." $name $host) -}}
{{- end -}}
{{- end -}}
{{- if eq (index $parts 0) "127" -}}
{{- fail (printf "%s points at the loopback host %q. Set a publicly reachable host for emailed links." $name $host) -}}
{{- end -}}
{{- end -}}
{{- if or (eq $host "localhost") (hasSuffix ".localhost" $host) (eq $host "0.0.0.0") -}}
{{- fail (printf "%s points at the loopback host %q. Set a publicly reachable host for emailed links." $name $host) -}}
{{- end -}}
{{- end -}}

{{/*
Shipped-placeholder check for credentials (ORISO-Helm#540): fail the render when
the value is empty, contains "changeme" in any case, or is shorter than 12
characters. Usernames pass 0 as the minimum length.
Usage: include "oriso.requireCredential" (list "global.secrets.x" $value 12)
*/}}
{{- define "oriso.requireCredential" -}}
{{- $name := index . 0 -}}
{{- $value := toString (index . 1 | default "") -}}
{{- $minLength := index . 2 -}}
{{- if eq (trim $value) "" -}}
{{- fail (printf "%s is empty. Set a real value in secrets.yaml." $name) -}}
{{- end -}}
{{- if contains "changeme" (lower $value) -}}
{{- fail (printf "%s still contains the shipped placeholder \"changeme\". Set a real value in secrets.yaml." $name) -}}
{{- end -}}
{{- if lt (len $value) $minLength -}}
{{- fail (printf "%s is shorter than %d characters. Use a generated value, e.g. openssl rand -base64 24." $name $minLength) -}}
{{- end -}}
{{- end -}}

{{/*
Catch-all for the shipped placeholder (ORISO-Helm#540): walks every value,
subcharts included, and fails on the first string containing "changeme" in any
case, naming its full path. No other shipped value contains it.
Usage: include "oriso.rejectPlaceholderValues" (list "" .Values)
*/}}
{{- define "oriso.rejectPlaceholderValues" -}}
{{- $path := index . 0 -}}
{{- $value := index . 1 -}}
{{- if kindIs "map" $value -}}
{{- range $key, $child := $value -}}
{{- include "oriso.rejectPlaceholderValues" (list (ternary $key (printf "%s.%s" $path $key) (eq $path "")) $child) -}}
{{- end -}}
{{- else if kindIs "slice" $value -}}
{{- range $index, $child := $value -}}
{{- include "oriso.rejectPlaceholderValues" (list (printf "%s[%d]" $path $index) $child) -}}
{{- end -}}
{{- else if and (kindIs "string" $value) (contains "changeme" (lower $value)) -}}
{{- fail (printf "%s still contains the shipped placeholder \"changeme\". Set a real value in secrets.yaml." $path) -}}
{{- end -}}
{{- end -}}

{{/*
Shared host[:port] check for global.domainName and the host of explicit URLs:
DNS labels of 1-63 chars that neither start nor end with a hyphen, no empty
labels, optional port 1-65535.
Usage: include "oriso.validateHost" (list "global.domainName" $hostPort)
*/}}
{{- define "oriso.validateHost" -}}
{{- $name := index . 0 -}}
{{- $hostPort := index . 1 -}}
{{- $label := "[A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?" -}}
{{- if not (regexMatch (printf "^%s(\\.%s)*(:[0-9]{1,5})?$" $label $label) $hostPort) -}}
{{- fail (printf "%s must contain a valid host name: DNS labels without empty or hyphen-bounded parts, no scheme, path, trailing slash or whitespace (got %q)" $name $hostPort) -}}
{{- end -}}
{{- if contains ":" $hostPort -}}
{{- $port := atoi (last (splitList ":" $hostPort)) -}}
{{- if or (lt $port 1) (gt $port 65535) -}}
{{- fail (printf "%s has a port outside 1-65535 (got %q)" $name $hostPort) -}}
{{- end -}}
{{- end -}}
{{- end -}}

{{/* The validated public host name, e.g. dev.example.org. */}}
{{- define "oriso.domainName" -}}
{{- $domain := toString (.Values.global.domainName | default "") -}}
{{- if eq (trim $domain) "" -}}
{{- fail "global.domainName is required: set the public host name of this installation (e.g. app.example.org, no scheme, no path). There is no default on purpose." -}}
{{- end -}}
{{- include "oriso.rejectUrlPlaceholder" (list "global.domainName" $domain $domain) -}}
{{- include "oriso.validateHost" (list "global.domainName" $domain) -}}
{{- if contains ":" $domain -}}
{{- fail (printf "global.domainName must not contain a port (got %q): it is used as Ingress host and TLS host. Use the explicit userService.*BaseUrl overrides for non-default ports." $domain) -}}
{{- end -}}
{{- $domain -}}
{{- end -}}

{{/* The public origin <scheme>://<domainName>; scheme is https, or http when global.enableTls is false. */}}
{{- define "oriso.publicOrigin" -}}
{{- if .Values.global.enableTls }}https{{ else }}http{{ end }}://{{ include "oriso.domainName" . -}}
{{- end -}}

{{/* ADR-011: App and Admin share one origin. Allow their return paths under that host. */}}
{{- define "oriso.keycloakAppClientUrlPolicy" -}}
{{- $origin := include "oriso.publicOrigin" . -}}
{{- dict "redirectUris" (list (printf "%s/*" $origin)) "webOrigins" (list $origin) | mustToJson -}}
{{- end -}}

{{/*
An explicitly set public URL wins but must be absolute http(s), without
trailing slash or placeholder; empty falls back to the derived URL.
Usage: include "oriso.publicUrl" (list "userService.x" .Values.userService.x $derived)
*/}}
{{- define "oriso.publicUrl" -}}
{{- $name := index . 0 -}}
{{- $value := toString (index . 1 | default "") -}}
{{- $derived := index . 2 -}}
{{- if eq (trim $value) "" -}}
{{- $derived -}}
{{- else -}}
{{- include "oriso.rejectUrlPlaceholder" (list $name $value (regexReplaceAll "^[a-zA-Z]+://([^/]*).*$" $value "${1}")) -}}
{{- if not (regexMatch "^https?://[^/\\s]+(/[^\\s]*[^/\\s])?$" $value) -}}
{{- fail (printf "%s must be an absolute http(s) URL without trailing slash (got %q). Leave it empty to derive it from global.domainName." $name $value) -}}
{{- end -}}
{{- include "oriso.validateHost" (list $name (regexReplaceAll "^https?://([^/]+).*$" $value "${1}")) -}}
{{- $value -}}
{{- end -}}
{{- end -}}

{{/*
Default image pull policy for chart-managed workloads. Keep this value
environment-overridable from values.yaml/secrets.yaml instead of hardcoding it
in templates.
*/}}
{{- define "oriso.imagePullPolicy" -}}
{{- default "Always" .Values.global.imagePullPolicy -}}
{{- end -}}

{{- define "oriso.ingress.standardRoutePolicies" -}}
{{- $enabled := dig "useStandardRoutePolicies" false (.Values.nginxController | default dict) -}}
{{- if not (kindIs "bool" $enabled) -}}
{{- fail "nginxController.useStandardRoutePolicies must be a boolean" -}}
{{- end -}}
{{- $enabled -}}
{{- end -}}

{{- define "oriso.ingress.permissionsPolicy" -}}
camera=(self "{{ . }}"), microphone=(self "{{ . }}"), display-capture=(self "{{ . }}")
{{- end -}}

{{- define "oriso.ingress.permissionsPolicyAnnotation" -}}
{{- if eq (include "oriso.ingress.standardRoutePolicies" .root) "true" -}}
nginx.ingress.kubernetes.io/custom-headers: {{ printf "%s/%s" .root.Release.Namespace .configMap | quote }}
{{- else -}}
nginx.ingress.kubernetes.io/configuration-snippet: {{ printf "add_header Permissions-Policy '%s' always;" (include "oriso.ingress.permissionsPolicy" .origin) | quote }}
{{- end -}}
{{- end -}}

{{- define "oriso.ingress.rateLimitStatusAnnotation" -}}
{{- if ne (include "oriso.ingress.standardRoutePolicies" .) "true" -}}
nginx.ingress.kubernetes.io/configuration-snippet: |
  limit_req_status 429;
{{- end -}}
{{- end -}}

{{/*
Resolve whether ORISO services should export OTLP telemetry.
Enabling the bundled SigNoz dependency turns this on automatically unless
global.observability.autoEnableWithSignoz is explicitly false.
*/}}
{{- define "oriso.observabilityEnabled" -}}
{{- $observability := get .Values.global "observability" | default dict -}}
{{- $autoEnableWithSignoz := true -}}
{{- if hasKey $observability "autoEnableWithSignoz" -}}
{{- $autoEnableWithSignoz = get $observability "autoEnableWithSignoz" -}}
{{- end -}}
{{- $signoz := get .Values "signoz" | default dict -}}
{{- $signozEnabled := get $signoz "enabled" | default false -}}
{{- if or (get $observability "otlpEnabled") (and $signozEnabled $autoEnableWithSignoz) -}}true{{- else -}}false{{- end -}}
{{- end -}}

{{/*
Resolve the OTLP HTTP collector host. A manually supplied collector wins; when
the bundled SigNoz chart is enabled, use its in-cluster collector service.
*/}}
{{- define "oriso.otlpCollectorHost" -}}
{{- $observability := get .Values.global "observability" | default dict -}}
{{- $signoz := get .Values "signoz" | default dict -}}
{{- $signozEnabled := get $signoz "enabled" | default false -}}
{{- if get $observability "otlpCollectorHost" -}}
{{- get $observability "otlpCollectorHost" -}}
{{- else if $signozEnabled -}}
{{- printf "%s.%s:%v" (include "oriso.signozOtelCollectorServiceName" .) .Release.Namespace (get $signoz "orisoOtelCollectorHttpPort" | default 4318) -}}
{{- end -}}
{{- end -}}

{{- /* The vendored chart's signoz.fullname: names the SigNoz StatefulSet and Service. */ -}}
{{- define "oriso.signozFullname" -}}
{{- $signoz := get .Values "signoz" | default dict -}}
{{- $name := get $signoz "nameOverride" | default "signoz" -}}
{{- get $signoz "fullnameOverride" | default (contains $name .Release.Name | ternary .Release.Name (printf "%s-%s" .Release.Name $name)) | trunc 63 | trimSuffix "-" -}}
{{- end -}}

{{- define "oriso.signozServiceName" -}}
{{- $signoz := get .Values "signoz" | default dict -}}
{{- default (include "oriso.signozFullname" .) (get $signoz "orisoServiceNameOverride" | default "") -}}
{{- end -}}

{{- define "oriso.signozRouteGatewayName" -}}
{{- printf "%s-route-gateway" (include "oriso.signozServiceName" . | trunc 49 | trimSuffix "-") -}}
{{- end -}}

{{- define "oriso.signozInternalApiUrl" -}}
{{- $signoz := get .Values "signoz" | default dict -}}
{{- $app := get $signoz "signoz" | default dict -}}
{{- $service := get $app "service" | default dict -}}
{{- $env := get $app "env" | default dict -}}
{{- /* SigNoz v0.135.1 strips the external URL path from API routes. */ -}}
{{- $path := (urlParse (get $env "signoz_global_external__url" | default "")).path | trimSuffix "/" -}}
{{- printf "http://%s:%v%s" (include "oriso.signozServiceName" .) (get $service "port" | default 8080) $path -}}
{{- end -}}

{{- /* The vendored chart's otelCollector.fullname. */ -}}
{{- define "oriso.signozOtelCollectorServiceName" -}}
{{- $signoz := get .Values "signoz" | default dict -}}
{{- $collector := printf "%s-%s" (include "oriso.signozFullname" .) (dig "otelCollector" "name" "otel-collector" $signoz) | trunc 63 | trimSuffix "-" -}}
{{- default $collector (get $signoz "orisoOtelCollectorServiceNameOverride" | default "") -}}
{{- end -}}

{{- define "oriso.signozExternalUrl" -}}
{{- $signoz := get .Values "signoz" | default dict -}}
{{- /* The SigNoz ingress is TLS-only, so this fallback stays https regardless of global.enableTls. */ -}}
{{- $explicit := get $signoz "externalUrl" | default "" -}}
{{- if $explicit -}}
{{- $explicit -}}
{{- else -}}
{{- printf "https://%s/signoz" (include "oriso.domainName" .) -}}
{{- end -}}
{{- end -}}

{{/*
Mirror the vendored ClickHouse chart's public naming contract so the parent
chart can bind cluster-scoped discovery permissions to the exact operator
service account. The render contract compares this result with the rendered
operator Deployment and will fail if an upstream chart update changes it.
*/}}
{{- define "oriso.signozClickhouseFullname" -}}
{{- $signoz := get .Values "signoz" | default dict -}}
{{- $clickhouse := get $signoz "clickhouse" | default dict -}}
{{- $fullnameOverride := get $clickhouse "fullnameOverride" | default "" -}}
{{- if $fullnameOverride -}}
{{- $fullnameOverride | trunc 63 | trimSuffix "-" -}}
{{- else -}}
{{- $name := get $clickhouse "nameOverride" | default "clickhouse" -}}
{{- if contains $name .Release.Name -}}
{{- .Release.Name | trunc 63 | trimSuffix "-" -}}
{{- else -}}
{{- printf "%s-%s" .Release.Name $name | trunc 63 | trimSuffix "-" -}}
{{- end -}}
{{- end -}}
{{- end -}}

{{- define "oriso.signozClickhouseOperatorFullname" -}}
{{- $signoz := get .Values "signoz" | default dict -}}
{{- $clickhouse := get $signoz "clickhouse" | default dict -}}
{{- $operator := get $clickhouse "clickhouseOperator" | default dict -}}
{{- printf "%s-%s" (include "oriso.signozClickhouseFullname" .) (get $operator "name" | default "operator") | trunc 63 | trimSuffix "-" -}}
{{- end -}}

{{- define "oriso.signozClickhouseOperatorServiceAccountName" -}}
{{- $signoz := get .Values "signoz" | default dict -}}
{{- $clickhouse := get $signoz "clickhouse" | default dict -}}
{{- $operator := get $clickhouse "clickhouseOperator" | default dict -}}
{{- $serviceAccount := get $operator "serviceAccount" | default dict -}}
{{- $create := true -}}
{{- if hasKey $serviceAccount "create" -}}
{{- $create = get $serviceAccount "create" -}}
{{- end -}}
{{- if $create -}}
{{- get $serviceAccount "name" | default (include "oriso.signozClickhouseOperatorFullname" .) -}}
{{- else -}}
{{- get $serviceAccount "name" | default "default" -}}
{{- end -}}
{{- end -}}

{{- define "oriso.signozClickhouseNamespace" -}}
{{- $signoz := get .Values "signoz" | default dict -}}
{{- $clickhouse := get $signoz "clickhouse" | default dict -}}
{{- get $clickhouse "namespace" | default .Release.Namespace -}}
{{- end -}}

{{/*
Matrix identity (ADR-005, ORISO-Helm#366): the server_name is baked into every
user and room ID, so an empty or placeholder value must stop the install
instead of creating users under "your-server.local". An IPv4 address is
rejected the same way: it would be baked into every ID and could never move.
Usage: include "oriso.matrixServerName" (list "matrix.matrixServerName" $value)
*/}}
{{- define "oriso.matrixServerName" -}}
{{- $name := index . 0 -}}
{{- $value := toString (index . 1 | default "") -}}
{{- if eq (trim $value) "" -}}
{{- fail (printf "%s is required: set the Matrix server name of this installation (a host name, fixed for its lifetime). There is no default on purpose." $name) -}}
{{- end -}}
{{- if contains "your-server" (lower $value) -}}
{{- fail (printf "%s is still a placeholder (got %q). Set the real Matrix server name for this environment." $name $value) -}}
{{- end -}}
{{- include "oriso.rejectUrlPlaceholder" (list $name $value $value) -}}
{{- if regexMatch "^[0-9]{1,3}(\\.[0-9]{1,3}){3}(:[0-9]+)?$" $value -}}
{{- fail (printf "%s must be a DNS host name, not an IPv4 address (got %q): the Matrix server name is part of every user and room ID and cannot be changed after install (ADR-005). There is no fallback; set the real Matrix host." $name $value) -}}
{{- end -}}
{{- include "oriso.validateHost" (list $name $value) -}}
{{- end -}}

{{/*
In-cluster Keycloak admin endpoint for the post-install Jobs. It lives entirely
in values: a default host here would be the address that actually ships, while
an operator looks for it in values. tpl resolves the namespace, which only the
release knows.
*/}}
{{- define "oriso.keycloakAdminUrl" -}}
{{- $verify := default (dict) .Values.global.keycloak.verifyTwoFactorContract -}}
{{- required "global.keycloak.verifyTwoFactorContract.adminUrl must be set - see values.yaml.default" (tpl ($verify.adminUrl | default "") .) -}}
{{- end -}}

{{/*
SigNoz collection agents (ORISO-Helm#392). Names and selector labels are kept
byte-identical to what the vendored k8s-infra subchart produced, so Pre-Dev
upgrades in place: app.kubernetes.io/name is part of the DaemonSet selector,
which is immutable.
*/}}
{{- define "oriso.signozCollector.name" -}}
k8s-infra
{{- end -}}

{{- define "oriso.signozCollector.agentFullname" -}}
{{ printf "%s-k8s-infra-otel-agent" .Release.Name }}
{{- end -}}

{{- define "oriso.signozCollector.clusterFullname" -}}
{{ printf "%s-k8s-infra-otel-deployment" .Release.Name }}
{{- end -}}

{{/* Selector labels. Argument: (dict "root" $ "component" "otel-agent") */}}
{{- define "oriso.signozCollector.selectorLabels" -}}
app.kubernetes.io/name: {{ include "oriso.signozCollector.name" .root }}
app.kubernetes.io/instance: {{ .root.Release.Name }}
app.kubernetes.io/component: {{ .component }}
{{- end -}}

{{- define "oriso.signozCollector.labels" -}}
helm.sh/chart: {{ printf "%s-%s" .root.Chart.Name .root.Chart.Version | replace "+" "_" | trunc 63 | trimSuffix "-" }}
app.kubernetes.io/version: {{ include "oriso.signozCollector.imageTag" .root | quote }}
app.kubernetes.io/managed-by: {{ .root.Release.Service }}
{{ include "oriso.signozCollector.selectorLabels" . }}
{{- end -}}

{{- define "oriso.signozCollector.imageTag" -}}
{{- $c := get .Values "signozCollector" | default dict -}}
{{- $image := get $c "image" | default dict -}}
{{- required "signozCollector.image.tag must be set" (get $image "tag" | default "") -}}
{{- end -}}

{{/*
The collector image is pinned to an exact upstream version, so it defaults to
IfNotPresent rather than the Always that ORISO services use for mutable dev
tags: on a DaemonSet, Always re-pulls on every node on every pod restart.
*/}}
{{- define "oriso.signozCollector.imagePullPolicy" -}}
{{- $c := get .Values "signozCollector" | default dict -}}
{{- $image := get $c "image" | default dict -}}
{{- get $image "pullPolicy" | default "IfNotPresent" -}}
{{- end -}}

{{- define "oriso.signozCollector.image" -}}
{{- $c := get .Values "signozCollector" | default dict -}}
{{- $image := get $c "image" | default dict -}}
{{- $repo := required "signozCollector.image.repository must be set" (get $image "repository" | default "") -}}
{{- printf "%s:%s" $repo (include "oriso.signozCollector.imageTag" .) -}}
{{- end -}}

{{/* Shared pod env. Argument: (dict "root" $ "component" "otel-agent" "attrs" "...") */}}
{{- define "oriso.signozCollector.env" -}}
{{- $c := get .root.Values "signozCollector" | default dict -}}
- name: OTEL_EXPORTER_OTLP_ENDPOINT
  value: http://{{ include "oriso.signozOtelCollectorServiceName" .root }}:4318
- name: OTEL_SECRETS_PATH
  value: /secrets
- name: K8S_CLUSTER_NAME
  value: {{ get $c "clusterName" | default "" | quote }}
- name: DEPLOYMENT_ENVIRONMENT
  value: {{ get (get .root.Values.global "observability" | default dict) "deploymentEnvironment" | default "" | quote }}
- name: K8S_NODE_NAME
  valueFrom:
    fieldRef:
      fieldPath: spec.nodeName
- name: K8S_POD_IP
  valueFrom:
    fieldRef:
      apiVersion: v1
      fieldPath: status.podIP
- name: K8S_HOST_IP
  valueFrom:
    fieldRef:
      fieldPath: status.hostIP
- name: K8S_POD_NAME
  valueFrom:
    fieldRef:
      fieldPath: metadata.name
- name: K8S_POD_UID
  valueFrom:
    fieldRef:
      fieldPath: metadata.uid
- name: K8S_NAMESPACE
  valueFrom:
    fieldRef:
      fieldPath: metadata.namespace
- name: SIGNOZ_COMPONENT
  value: {{ .component }}
- name: OTEL_RESOURCE_ATTRIBUTES
  value: {{ .attrs }}
{{- end -}}

{{/* Liveness/readiness on the health_check extension. */}}
{{- define "oriso.signozCollector.probes" -}}
livenessProbe:
  httpGet:
    port: 13133
    path: /
  initialDelaySeconds: 10
  periodSeconds: 10
  timeoutSeconds: 5
  successThreshold: 1
  failureThreshold: 6
readinessProbe:
  httpGet:
    port: 13133
    path: /
  initialDelaySeconds: 10
  periodSeconds: 10
  timeoutSeconds: 5
  successThreshold: 1
  failureThreshold: 6
{{- end -}}

{{- define "oriso.signozCollector.enabled" -}}
{{- $c := get .Values "signozCollector" | default dict -}}
{{- get $c "enabled" | default false -}}
{{- end -}}

{{- /*
Application metrics (nginx, Keycloak, Synapse) scraped by the SigNoz cluster
collector. One global switch so the Keycloak subchart can read it too;
observability-validation.yaml requires signozCollector.enabled with it.
*/ -}}
{{- define "oriso.appMetrics.enabled" -}}
{{- $observability := get (.Values.global | default dict) "observability" | default dict -}}
{{- if get $observability "appMetrics" -}}true{{- else -}}false{{- end -}}
{{- end -}}

{{- /*
Data store metrics (MariaDB, MongoDB, RabbitMQ via read-only monitoring users;
Redis via its existing exporter sidecar), collected by the SigNoz cluster
collector. Global so the Redis subchart can read it.
*/ -}}
{{- define "oriso.dbMetrics.enabled" -}}
{{- $observability := get (.Values.global | default dict) "observability" | default dict -}}
{{- if get $observability "dbMetrics" -}}true{{- else -}}false{{- end -}}
{{- end -}}

{{- /* The annotation-based pod scrape runs when either kind of metrics is on (Redis uses it too). */ -}}
{{- define "oriso.podScrape.enabled" -}}
{{- if or (eq (include "oriso.appMetrics.enabled" .) "true") (eq (include "oriso.dbMetrics.enabled" .) "true") -}}true{{- else -}}false{{- end -}}
{{- end -}}

{{- /*
Pod annotations the cluster collector's prometheus receiver discovers.
Usage: include "oriso.appMetrics.podAnnotations" (dict "job" "nginx" "port" 10254 "path" "/metrics")
*/ -}}
{{- define "oriso.appMetrics.podAnnotations" -}}
oriso.io/scrape: "true"
oriso.io/job: {{ .job | quote }}
oriso.io/port: {{ .port | toString | quote }}
oriso.io/path: {{ .path | quote }}
{{- end -}}

{{- define "oriso.backendServiceClientsChecksum" -}}
{{- printf "%s\x00%s\x00%s\x00%s\x00%s\x00%s\x00%s\x00%s\x00%s\x00%s\x00%s\x00%s\x00%s\x00%s" .Values.global.keycloak.backendTechnicalClientId .Values.global.keycloak.serviceAdminClientId .Values.global.keycloak.serviceTechUserId .Values.global.keycloak.serviceAdminSubject (.Values.global.secrets.keycloakBackendTechnicalClientSecret | default "") (.Values.global.secrets.keycloakBackendAdminClientSecret | default "") (toJson (.Values.global.keycloak.taskIdentities | default dict)) (.Values.global.secrets.keycloakTaskIdentitySetupClientSecret | default "") (.Values.global.secrets.keycloakTaskIdentityAccountCreateClientSecret | default "") (.Values.global.secrets.keycloakTaskIdentityAccountAdminClientSecret | default "") (.Values.global.secrets.keycloakTaskIdentityMailClientSecret | default "") (.Values.global.secrets.keycloakTaskIdentityRuntimeClientSecret | default "") (.Values.global.secrets.taskIdentityTenantCreationContextKey | default "") (.Values.global.secrets.taskIdentityWizardPolicyContextKey | default "") | sha256sum -}}
{{- end -}}

{{/*
Trace resource attributes and sampling for the Spring Boot services.
Argument: (dict "root" $ "image" "<image reference>"). Renders nothing unless
OTLP export is on. Spring Boot reads OTEL_RESOURCE_ATTRIBUTES itself, and the
sampling env var binds to management.tracing.sampling.probability.
*/}}
{{- define "oriso.springTelemetryEnv" -}}
{{- if eq (include "oriso.observabilityEnabled" .root) "true" -}}
{{- $o := get .root.Values.global "observability" | default dict -}}
{{- $ref := toString .image -}}
{{- $version := "unknown" -}}
{{- if contains "@" $ref -}}
{{- $version = trunc 19 (last (splitList "@" $ref)) -}}
{{- else if contains ":" (last (splitList "/" $ref)) -}}
{{- $version = last (splitList ":" $ref) -}}
{{- end }}
- name: OTEL_RESOURCE_ATTRIBUTES
  value: {{ printf "deployment.environment=%s,service.version=%s" (get $o "deploymentEnvironment" | default "unknown") $version | quote }}
{{- /* toString, not `with`: a numeric 0.0 must still disable sampling. */ -}}
{{- $sampling := get $o "tracingSamplingProbability" -}}
{{- if and (hasKey $o "tracingSamplingProbability") (ne (toString $sampling) "") (ne (toString $sampling) "<nil>") }}
- name: MANAGEMENT_TRACING_SAMPLING_PROBABILITY
  value: {{ $sampling | toString | quote }}
{{- end }}
{{- if get $o "testRunBaggage" }}
- name: MANAGEMENT_TRACING_BAGGAGE_REMOTEFIELDS
  value: "test.run.id"
- name: MANAGEMENT_TRACING_BAGGAGE_TAGFIELDS
  value: "test.run.id"
{{- end }}
{{- end -}}
{{- end -}}

{{/*
Browser Web Vitals ingest URL, or "" when browser telemetry is off.
*/}}
{{- define "oriso.webVitalsUrl" -}}
{{- $o := get .Values.global "observability" | default dict -}}
{{- $wv := get $o "webVitals" | default dict -}}
{{- $signoz := get .Values "signoz" | default dict -}}
{{- if and (get $wv "enabled" | default false) (get $signoz "enabled" | default false) -}}
{{- printf "%s/signoz-rum/v1/metrics" (include "oriso.publicOrigin" .) -}}
{{- end -}}
{{- end -}}

{{- define "oriso.webVitalsIntervalMillis" -}}
{{- $o := get .Values.global "observability" | default dict -}}
{{- get (get $o "webVitals" | default dict) "exportIntervalMillis" | default 60000 | toString -}}
{{- end -}}

{{/*
Preserve the deployed catalogue mode. Helm treats a non-empty string, including
"false", as true in the original single-domain conditional. Changing that setting
affects all ConsultingTypeService routes and requires a separate migration.
*/}}
{{- define "oriso.topicMultitenancyEnabled" -}}
{{- $multitenancy := dig "multitenancyEnabled" false .Values.global | toString | lower -}}
{{- $singleDomain := dig "multitenancyWithSingleDomainEnabled" false .Values.global | toString | lower -}}
{{- if not (has $multitenancy (list "true" "false")) -}}
{{- fail "global.multitenancyEnabled must be true or false" -}}
{{- end -}}
{{- if not (has $singleDomain (list "true" "false")) -}}
{{- fail "global.multitenancyWithSingleDomainEnabled must be true or false" -}}
{{- end -}}
{{- and (eq $multitenancy "true") (not .Values.global.multitenancyWithSingleDomainEnabled) -}}
{{- end -}}

{{- define "oriso.agencyScopedTopicsEnabled" -}}
{{- $enabled := dig "scopedTopicsEnabled" false .Values.agencyService -}}
{{- if not (kindIs "bool" $enabled) -}}
{{- fail "agencyService.scopedTopicsEnabled must be a boolean" -}}
{{- end -}}
{{- $singleDomain := .Values.global.multitenancyWithSingleDomainEnabled -}}
{{- if and $enabled (kindIs "string" $singleDomain) (eq ($singleDomain | lower) "false") -}}
{{- fail "Migrate global.multitenancyWithSingleDomainEnabled to an unquoted boolean before enabling agencyService.scopedTopicsEnabled" -}}
{{- end -}}
{{- and $enabled (eq (include "oriso.topicMultitenancyEnabled" .) "true") -}}
{{- end -}}

{{/* Only evaluate for an enabled scoped client. A dotted host selects a tenant subdomain. */}}
{{- define "oriso.agencyScopedTopicsUrl" -}}
{{- $name := "agencyService.scopedTopicsUrl" -}}
{{- $url := dig "scopedTopicsUrl" "" .Values.agencyService -}}
{{- if or (not (kindIs "string" $url)) (not (regexMatch "^https?://[a-z][a-z0-9-]*(:[0-9]+)?$" $url)) -}}
{{- fail (printf "%s must be an HTTP(S) URL with a short Service name, optional port and no path" $name) -}}
{{- end -}}
{{- include "oriso.validateHost" (list $name (regexReplaceAll "^https?://" $url "")) -}}
{{- $url -}}
{{- end -}}

{{/*
agencyService.deletionAuditOutboxEnabled as a real boolean, read once for both services (#459).
AgencyService adds DELETION_AUDIT_READ when it is on, UserService pulls the outbox when it is on.
A quoted "false" (--set-string, or quotes in an override file) is truthy in a template `if` but
reaches UserService as the string false, so the two services would disagree. Fail at render time.
An unset or empty value means off. Returns "true" or "false".
*/}}
{{- define "oriso.deletionAuditOutboxEnabled" -}}
{{- $value := dig "deletionAuditOutboxEnabled" false (.Values.agencyService | default dict) -}}
{{- if kindIs "invalid" $value -}}
{{- $value = false -}}
{{- end -}}
{{- if and (kindIs "string" $value) (eq $value "") -}}
{{- $value = false -}}
{{- end -}}
{{- if not (kindIs "bool" $value) -}}
{{- fail (printf "agencyService.deletionAuditOutboxEnabled must be true or false without quotes (got %s %q). Use --set, not --set-string, and do not quote it in a values file." (kindOf $value) (toString $value)) -}}
{{- end -}}
{{- ternary "true" "false" $value -}}
{{- end -}}

{{/*
tenantService.tenantDeletionFinishEnabled as a real boolean, read once for both services
(ORISO-Admin#1525). TenantService requires TENANT_DELETION when it is on; UserService finishes Träger
deletions when it is on. Same rules as oriso.deletionAuditOutboxEnabled: a quoted value fails at
render time, unset or empty means off. Returns "true" or "false".
*/}}
{{- define "oriso.tenantDeletionFinishEnabled" -}}
{{- $value := dig "tenantDeletionFinishEnabled" false (.Values.tenantService | default dict) -}}
{{- if kindIs "invalid" $value -}}
{{- $value = false -}}
{{- end -}}
{{- if and (kindIs "string" $value) (eq $value "") -}}
{{- $value = false -}}
{{- end -}}
{{- if not (kindIs "bool" $value) -}}
{{- fail (printf "tenantService.tenantDeletionFinishEnabled must be true or false without quotes (got %s %q). Use --set, not --set-string, and do not quote it in a values file." (kindOf $value) (toString $value)) -}}
{{- end -}}
{{- ternary "true" "false" $value -}}
{{- end -}}

{{/*
Pod securityContext for chart workloads (ORISO-Helm#539). Arguments (dict):
  user        UID to run as; 0 or unset keeps the image user (root pods, see call site)
  group       GID, defaults to user
  fsGroup     group that owns the pod's volumes; changed only when the volume root differs
  lowPorts    true lets a non-root process listen on ports below 1024 (namespaced, safe sysctl)
*/}}
{{- define "oriso.podSecurityContext" -}}
{{- if .user }}
runAsNonRoot: true
runAsUser: {{ .user }}
runAsGroup: {{ .group | default .user }}
{{- end }}
{{- with .fsGroup }}
fsGroup: {{ . }}
fsGroupChangePolicy: OnRootMismatch
{{- end }}
{{- if .lowPorts }}
sysctls:
  - name: net.ipv4.ip_unprivileged_port_start
    value: "0"
{{- end }}
seccompProfile:
  type: RuntimeDefault
{{- end -}}

{{/*
Container securityContext for chart workloads (ORISO-Helm#539). Arguments (dict):
  readOnly    false when the image writes outside its mounted volumes (reason at call site)
  add         capabilities to keep after dropping ALL
*/}}
{{- define "oriso.containerSecurityContext" -}}
allowPrivilegeEscalation: false
readOnlyRootFilesystem: {{ ternary .readOnly true (hasKey . "readOnly") }}
capabilities:
  drop: ["ALL"]
  {{- with .add }}
  add: {{ toJson . }}
  {{- end }}
{{- end -}}

{{- /*
Container resources (Helm #701): the chart default for `name` from
oriso.resourceDefaults (end of this file), deep-merged with the operator override
`values` (a resources map, may be nil or {}). Unset keys keep the default.
Usage: resources: {{- include "oriso.resources" (dict "root" $ "name" "frontend" "values" .Values.frontend.resources) | nindent 12 }}
*/ -}}
{{- define "oriso.resources" -}}
{{- $all := include "oriso.resourceDefaults" .root | fromYaml -}}
{{- $defaults := get $all .name -}}
{{- if not $defaults -}}
{{- fail (printf "oriso.resourceDefaults has no entry %q" .name) -}}
{{- end -}}
{{- toYaml (mergeOverwrite (deepCopy $defaults) (deepCopy (.values | default dict))) -}}
{{- end -}}

{{- /*
Resources for a Job, CronJob or init container of class `class`
(waitLoop, copyChown, pythonScript, dbClient, mongosh, kcadm), overridable
per class through jobResources.<class>.
*/ -}}
{{- define "oriso.jobResources" -}}
{{- $overrides := get .root.Values "jobResources" | default dict -}}
{{- include "oriso.resources" (dict "root" .root "name" .class "values" (get $overrides .class)) -}}
{{- end -}}

{{- /* Container resource defaults (Helm #701), read by oriso.resources above.
Plain YAML inside the define; kept in _helpers.tpl so every template that
includes the helpers also has the defaults. */ -}}
{{- define "oriso.resourceDefaults" }}
uploadClamd:
  requests: {cpu: 200m, memory: 1Gi}
  limits: {cpu: "1", memory: 3Gi}
uploadClamdSeed:
  requests: {cpu: 50m, memory: 32Mi}
  limits: {cpu: 500m, memory: 256Mi}
# Container resource defaults for workloads templated in this chart (Helm #701).
#
# Every container renders these unless the operator overrides them. An
# override deep-merges into the default: setting only limits.memory keeps the
# default requests, and `resources: {}` keeps all defaults. The override key
# of each entry is named next to it. Subcharts keep their defaults in
# charts/<name>/values.yaml, SigNoz in charts/signoz/values.yaml.
#
# Sizing: Dev, 25 Nov - 3 Dec 2026, SigNoz container.cpu.usage and
# container.memory.working_set (30 s samples):
#   requests.cpu    = CPU p99, rounded up to 10m (Java services: at least 100m)
#   requests.memory = memory p99, rounded up to 32 MiB
#   limits.memory   = max(previous Dev limit, 1.25 x 7-day peak)
#   limits.cpu      = max(previous Dev limit, 1.5 x CPU peak), only for small
#                     stateless containers
# No CPU limit, on purpose, for the Java services, Synapse and LiveKit: they
# burst to 1-2.6 cores at startup or under load, CPU is compressible (no OOM
# risk), and a CFS cap only slows startup and request latency. Their CPU
# request is their guaranteed share when a node is busy.
# The Java images run with -XX:MaxRAMPercentage=75: limits.memory also sets
# the heap.

# Java services (no CPU limit).
userservice:            # userService.resources; peak 1343 MiB (#698, 23-30 Nov)
  requests: {cpu: 170m, memory: 1536Mi}
  limits: {memory: 2Gi}
agencyservice:          # agencyService.resources
  requests: {cpu: 100m, memory: 736Mi}
  limits: {memory: 1280Mi}
consultingtypeservice:  # consultingTypeService.resources
  requests: {cpu: 100m, memory: 704Mi}
  limits: {memory: 1Gi}
tenantservice:          # tenantService.resources
  requests: {cpu: 110m, memory: 608Mi}
  limits: {memory: 1Gi}
addonservice:           # addonService.resources
  requests: {cpu: 100m, memory: 640Mi}
  limits: {memory: 1Gi}

# Matrix and calls.
synapse:                # matrix.resources; no CPU limit: throttling delays every client request
  requests: {cpu: 190m, memory: 320Mi}
  limits: {memory: 1Gi}
matrixPostgres:         # matrix.postgresResources; database, no CPU limit
  requests: {cpu: 90m, memory: 768Mi}
  limits: {memory: 2Gi}
livekit:                # livekit.resources; media SFU, no CPU limit (throttling = call jitter)
  requests: {cpu: 10m, memory: 96Mi}
  limits: {memory: 512Mi}
elementCall:            # elementCall.resources
  requests: {cpu: 10m, memory: 32Mi}
  limits: {cpu: 200m, memory: 64Mi}
matrixrtcGateway:       # matrixrtcAuth.gateway.resources
  requests: {cpu: 10m, memory: 96Mi}
  limits: {cpu: 500m, memory: 192Mi}
matrixrtcAuthorization: # matrixrtcAuth.upstream.resources
  requests: {cpu: 10m, memory: 32Mi}
  limits: {cpu: 200m, memory: 128Mi}

# Frontends and tools.
frontend:               # frontend.resources
  requests: {cpu: 70m, memory: 96Mi}
  limits: {cpu: "1", memory: 256Mi}
admin:                  # admin.resources
  requests: {cpu: 10m, memory: 96Mi}
  limits: {cpu: 300m, memory: 256Mi}
storybook:              # storybook.resources (both storybook Deployments)
  requests: {cpu: 10m, memory: 32Mi}
  limits: {cpu: 500m, memory: 128Mi}
healthDashboard:        # healthDashboard.resources
  requests: {cpu: 10m, memory: 96Mi}
  limits: {cpu: 500m, memory: 192Mi}
nginxController:        # nginxController.resources; limits kept from Dev (#698) for traffic bursts
  requests: {cpu: 40m, memory: 160Mi}
  limits: {cpu: "1", memory: 512Mi}
ipAnonymizer:           # ipAnonymizer.resources; measured in ip-anonymizer-test
  requests: {cpu: 10m, memory: 16Mi}
  limits: {cpu: 200m, memory: 64Mi}
mediaScanner:           # mediaScanner.resources; not deployed on Dev, previous default kept
  requests: {cpu: 100m, memory: 256Mi}
  limits: {cpu: 500m, memory: 512Mi}
clamav:                 # mediaScanner.clamavResources; signatures need about 1 GiB
  requests: {cpu: 200m, memory: 1Gi}
  limits: {cpu: "1", memory: 2Gi}

# Observability workloads templated here (SigNoz itself: charts/signoz/values.yaml).
k8sInfraAgent:          # signozCollector.resources (DaemonSet, one per node)
  requests: {cpu: 60m, memory: 192Mi}
  limits: {cpu: 500m, memory: 512Mi}
k8sInfraDeployment:     # signozCollector.resources (cluster receiver)
  requests: {cpu: 40m, memory: 256Mi}
  limits: {cpu: 500m, memory: 512Mi}
signozMcpServer:        # signoz.orisoMcpServer.resources
  requests: {cpu: 10m, memory: 128Mi}
  limits: {cpu: 700m, memory: 512Mi}
signozIngressRouteGateway:  # signoz.orisoIngress.routeGatewayResources; previous fixed values
  requests: {cpu: 10m, memory: 32Mi}
  limits: {memory: 128Mi}
signozDeploymentIdentity:   # signoz.orisoObservability.deploymentIdentity.resources; previous fixed values
  requests: {cpu: 15m, memory: 24Mi}
  limits: {cpu: 150m, memory: 96Mi}

# Jobs, CronJobs and init containers, by kind of work (override: jobResources.<class>).
# They finish within one 30 s sample, so they are sized from the image, not measured.
waitLoop:               # busybox/curl/redis-cli polling a dependency; measured 9 MiB
  requests: {cpu: 10m, memory: 16Mi}
  limits: {cpu: 100m, memory: 64Mi}
copyChown:              # copies files or fixes ownership once
  requests: {cpu: 10m, memory: 16Mi}
  limits: {cpu: 500m, memory: 64Mi}
pythonScript:           # python:3.13-alpine reconcilers; measured 12-15 MiB, up to 322m CPU
  requests: {cpu: 25m, memory: 32Mi}
  limits: {cpu: 500m, memory: 128Mi}
dbClient:               # mariadb / mongo shell one-shots
  requests: {cpu: 25m, memory: 64Mi}
  limits: {cpu: 500m, memory: 256Mi}
mongosh:                # Node.js mongo shell
  requests: {cpu: 25m, memory: 128Mi}
  limits: {cpu: 500m, memory: 384Mi}
kcadm:                  # Keycloak admin CLI starts a JVM
  requests: {cpu: 50m, memory: 256Mi}
  limits: {cpu: "1", memory: 512Mi}
{{- end }}

{{/*
A whole number of at least 1, or a failed render that names the value.
Usage: include "oriso.positiveInteger" (dict "name" "matrix.example" "value" .Values.matrix.example)
*/}}
{{- define "oriso.positiveInteger" -}}
{{- $number := int64 .value -}}
{{- if or (lt $number 1) (ne (float64 .value) (float64 $number)) -}}
{{- fail (printf "%s must be a whole number of at least 1" .name) -}}
{{- end -}}
{{- $number -}}
{{- end }}

{{/* The upload limit in Synapse is on unless it is switched off (ORISO-Helm#99). */}}
{{- define "oriso.matrixUploadRateLimit.enabled" -}}
{{- $setting := toString (dig "enabled" true (.Values.matrix.uploadRateLimit | default dict)) -}}
{{- if not (has $setting (list "true" "false")) -}}
{{- fail "matrix.uploadRateLimit.enabled must be true or false" -}}
{{- end -}}
{{- $setting -}}
{{- end }}

{{/* Local INSTREAM listener shared by UserService pictures and legacy multipart uploads. */}}
{{- define "oriso.uploadScannerEnabled" -}}
{{- $scanner := dig "uploadScanner" "enabled" false .Values.userService -}}
{{- if not (kindIs "bool" $scanner) -}}
{{- fail "userService.uploadScanner.enabled must be a boolean" -}}
{{- end -}}
{{- $scanner -}}
{{- end -}}

{{- define "oriso.uploadScannerConfig" -}}
{{- $address := .Values.userService.uploadScanner.bindAddress -}}
{{- if or (not (kindIs "string" $address)) (ne $address "127.0.0.1") -}}
{{- fail "userService.uploadScanner.bindAddress must match the loopback client" -}}
{{- end -}}
User clamav
LocalSocket /tmp/clamd.sock
FixStaleSocket yes
TCPAddr {{ $address }}
TCPSocket 3310
TemporaryDirectory /tmp
StreamMaxLength 5M
MaxFileSize 32M
MaxScanSize 100M
MaxThreads 4
MaxQueue 8
AlertExceedsMax yes
AlertEncrypted yes
ConcurrentDatabaseReload no
{{- end -}}
