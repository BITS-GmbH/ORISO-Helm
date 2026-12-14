{{- /*
Opt-in Traefik routes (ORISO-Helm#667, docs/traefik-migration.md).

ingress-nginx stays the default controller. With traefik.enabled=true the chart
additionally renders Traefik IngressRoutes and Middlewares for the same public
host. They are served only by a Traefik installation that watches this
namespace, so both controllers can run side by side and DNS (or the load
balancer) decides which one receives live traffic.

Route priorities mirror ingress-nginx. On the shared host every path is a
regex location (use-regex applies host-wide), ordered by descending length of
the path string, while Exact paths always win. Each route therefore gets
1000 + 100 * len(nginx path), and Exact paths 100000 + 100 * len(path).
*/ -}}

{{- define "oriso.traefik.enabled" -}}
{{- $enabled := dig "enabled" false (.Values.traefik | default dict) -}}
{{- if not (kindIs "bool" $enabled) -}}
{{- fail "traefik.enabled must be a boolean" -}}
{{- end -}}
{{- $enabled -}}
{{- end -}}

{{- /* Fail on configurations whose NGINX behaviour has no faithful Traefik equivalent yet. */ -}}
{{- define "oriso.traefik.validate" -}}
{{- if (.Values.ipAnonymizer).enabled -}}
{{- fail "traefik.enabled=true does not support ipAnonymizer.enabled=true yet: the anonymizer replaces X-Real-IP/X-Forwarded-For through an ingress-nginx global auth hook (see docs/traefik-migration.md)" -}}
{{- end -}}
{{- if eq (include "oriso.matrixrtcLifecycle.enabled" .) "true" -}}
{{- fail "traefik.enabled=true does not support matrixrtcLifecycle.enabled=true yet: the policy gateway reads X-Original-URI, while Traefik forwardAuth sends X-Forwarded-Uri (see docs/traefik-migration.md)" -}}
{{- end -}}
{{- $signoz := get .Values "signoz" | default dict -}}
{{- $ingress := get $signoz "orisoIngress" | default dict -}}
{{- $observability := get .Values.global "observability" | default dict -}}
{{- $public := or (dig "enabled" true $ingress) (dig "webVitals" "enabled" false $observability) (dig "e2eTraceIngest" "enabled" false $observability) -}}
{{- if and (get $signoz "enabled") $public (not (get $ingress "prepareRouteGateway")) -}}
{{- fail "traefik.enabled=true with SigNoz requires signoz.orisoIngress.prepareRouteGateway=true: Traefik routes /signoz, RUM and E2E ingest through the route gateway instead of NGINX snippets" -}}
{{- end -}}
{{- $controller := (.Values.traefik).controller | default dict -}}
{{- $namespace := get $controller "namespace" | default "" -}}
{{- if not (and (kindIs "string" $namespace) (or (eq $namespace "") (regexMatch "^[a-z0-9]([-a-z0-9]*[a-z0-9])?$" $namespace))) -}}
{{- fail "traefik.controller.namespace must be a Kubernetes namespace name or empty" -}}
{{- end -}}
{{- if not (get $controller "podLabels") -}}
{{- fail "traefik.controller.podLabels must select the Traefik pods for the NetworkPolicy peers" -}}
{{- end -}}
{{- end -}}

{{- /* Labels on every Traefik resource; match them with the provider's labelSelector. */ -}}
{{- define "oriso.traefik.labels" -}}
app.kubernetes.io/managed-by: {{ .Release.Service }}
app.kubernetes.io/instance: {{ .Release.Name }}
{{- with (.Values.traefik).routeLabels }}
{{ toYaml . }}
{{- end }}
{{- end -}}

{{- define "oriso.traefik.entryPoint" -}}
{{- dig "entryPoints" .name .name (.root.Values.traefik | default dict) -}}
{{- end -}}

{{- define "oriso.traefik.tlsSecret" -}}
{{- printf "%s-tls" (.Values.global.domainName | replace "." "-") -}}
{{- end -}}

{{- define "oriso.traefik.callHost" -}}
{{- printf "acme%s" .Values.global.domainName -}}
{{- end -}}

{{- /* nginx size syntax (k/m/g, 1024-based; 0 = unlimited) to bytes. */ -}}
{{- define "oriso.traefik.bytes" -}}
{{- $size := toString . | trim -}}
{{- $match := regexFindAll "^([0-9]+)([kKmMgG]?)$" $size 1 -}}
{{- if not $match -}}
{{- fail (printf "Traefik body limits need nginx size syntax (for example 10m), got %q" $size) -}}
{{- end -}}
{{- $number := int64 (regexReplaceAll "[kKmMgG]$" $size "") -}}
{{- $unit := lower (regexReplaceAll "^[0-9]+" $size "") -}}
{{- $factor := get (dict "" 1 "k" 1024 "m" 1048576 "g" 1073741824) $unit -}}
{{- mul $number $factor -}}
{{- end -}}

{{- define "oriso.traefik.bodyMiddlewareName" -}}
{{- printf "traefik-max-body-%s" (include "oriso.traefik.bytes" .) -}}
{{- end -}}

{{- /* Body sizes needing a buffering middleware; the route helper names them the same way. */ -}}
{{- define "oriso.traefik.bodySizes" -}}
{{- $sizes := list (dig "defaultMaxBodySize" "1m" (.Values.traefik | default dict)) ((.Values.matrix).maxUploadSize | default "10m") -}}
{{- if (.Values.addonService).enabled -}}
{{- $sizes = append $sizes (dig "ingress" "proxyBodySize" "16m" .Values.addonService) -}}
{{- end -}}
{{- if (.Values.mediaScanner).enabled -}}
{{- $sizes = append $sizes .Values.mediaScanner.maxUploadSize -}}
{{- end -}}
{{- if (get .Values "signoz" | default dict).enabled -}}
{{- $sizes = concat $sizes (list "32k" "256k") -}}
{{- end -}}
{{- $bytes := list -}}
{{- range $sizes -}}
{{- $value := include "oriso.traefik.bytes" . -}}
{{- if ne $value "0" -}}
{{- $bytes = append $bytes $value -}}
{{- end -}}
{{- end -}}
{{- toJson (uniq $bytes) -}}
{{- end -}}

{{- /* Priority of an nginx path: Exact first, then longer path strings. */ -}}
{{- define "oriso.traefik.priority" -}}
{{- if .exact -}}
{{- add 100000 (mul 100 (len .path)) -}}
{{- else -}}
{{- add 1000 (mul 100 (len .path)) -}}
{{- end -}}
{{- end -}}

{{- /*
One logical route, as entries of an IngressRoute's spec.routes.

dict keys:
  root         chart root context
  match        Traefik rule
  priority     integer
  service      Service name; port: number or port name
  middlewares  list of Middleware names in the route's namespace, applied in order
  bodyLimit    nginx size for requests with a body; "" uses traefik.defaultMaxBodySize, "0" none
  accessLogs   false to turn off access logs for this route (signaling tokens in URLs)

With a body limit, requests other than GET/HEAD get a second route with a
buffering middleware, so downloads, long polls and WebSocket upgrades stream
unbuffered exactly as before.
*/ -}}
{{- define "oriso.traefik.route" -}}
{{- $root := .root -}}
{{- $limit := .bodyLimit | default (dig "defaultMaxBodySize" "1m" ($root.Values.traefik | default dict)) -}}
{{- $bytes := include "oriso.traefik.bytes" $limit -}}
{{- $middlewares := .middlewares | default list -}}
{{- $variants := list (dict "match" .match "priority" (int .priority) "middlewares" $middlewares) -}}
{{- if ne $bytes "0" -}}
{{- $variants = prepend $variants (dict "match" (printf "(%s) && !Method(`GET`) && !Method(`HEAD`)" .match) "priority" (add (int .priority) 50) "middlewares" (append $middlewares (include "oriso.traefik.bodyMiddlewareName" $limit))) -}}
{{- end -}}
{{- range $variants }}
- kind: Rule
  match: {{ .match | quote }}
  priority: {{ .priority }}
  {{- if .middlewares }}
  middlewares:
    {{- range .middlewares }}
    - name: {{ . }}
    {{- end }}
  {{- end }}
  {{- if eq (toString (get $ "accessLogs")) "false" }}
  observability:
    accessLogs: false
  {{- end }}
  services:
    - name: {{ $.service }}
      port: {{ $.port }}
{{- end }}
{{- end -}}

{{- /* Middlewares in front of every gated API route when the account inactivity gate is on. */ -}}
{{- define "oriso.traefik.gate" -}}
{{- if eq (include "oriso.accountInactivity.accessGateEnabled" .) "true" -}}
{{- toJson (list "traefik-account-inactivity-gate") -}}
{{- else -}}
{{- toJson list -}}
{{- end -}}
{{- end -}}
