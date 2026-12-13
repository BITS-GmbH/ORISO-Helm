{{/* Missing optional lifecycle configuration is disabled; explicit invalid values fail. */}}
{{- define "oriso.matrixrtcLifecycle.enabled" -}}
{{- $cfg := .Values.matrixrtcLifecycle | default dict -}}
{{- $enabled := false -}}
{{- if hasKey $cfg "enabled" -}}
{{- $enabled = $cfg.enabled -}}
{{- end -}}
{{- if not (kindIs "bool" $enabled) -}}
{{- fail "matrixrtcLifecycle.enabled must be a boolean" -}}
{{- end -}}
{{- $enabled | toString -}}
{{- end -}}

{{/* The media gate must not be enabled against legacy host-network runtime configuration. */}}
{{- define "oriso.matrixrtcLifecycle.validate" -}}
{{- $cfg := .Values.matrixrtcLifecycle | default dict -}}
{{- if eq (include "oriso.matrixrtcLifecycle.enabled" .) "true" -}}
{{- $_ := required "matrixrtcLifecycle.tokenRevision is required and must change on token rotation" $cfg.tokenRevision -}}
{{- $_ := required "matrixrtcLifecycle.livekit.nodeHostname must identify the node owning nodeIp" $cfg.livekit.nodeHostname -}}
{{- $secret := required "matrixrtcLifecycle.existingSecret.name must name a separately provisioned dedicated secret" $cfg.existingSecret.name -}}
{{- $_ := required "matrixrtcLifecycle.existingSecret.tokenKey is required" $cfg.existingSecret.tokenKey -}}
{{- $config := required "matrixrtcLifecycle.livekit.existingConfigSecret.name must name a separately provisioned lifecycle config secret" $cfg.livekit.existingConfigSecret.name -}}
{{- $_ := required "matrixrtcLifecycle.livekit.existingConfigSecret.key is required" $cfg.livekit.existingConfigSecret.key -}}
{{- if has "matrix-synapse-credentials" (list $secret $config) -}}
{{- fail "matrixrtcLifecycle credentials must be separate from matrix-synapse-credentials" -}}
{{- end -}}
{{- if eq $config .Values.livekit.existingConfigSecret.name -}}
{{- fail "matrixrtcLifecycle must use a separate LiveKit config secret, not the legacy host-network config" -}}
{{- end -}}
{{- if or (eq $secret .Values.matrixrtcAuth.existingSecret.name) (eq $secret $config) (eq $secret .Values.livekit.existingConfigSecret.name) -}}
{{- fail "matrixrtcLifecycle requires a dedicated shared-secret resource, separate from JWT/config credentials" -}}
{{- end -}}
{{- $ip := required "matrixrtcLifecycle.livekit.nodeIp must be the operator-verified public IPv4 address" $cfg.livekit.nodeIp -}}
{{- if not (regexMatch "^([0-9]{1,3}\\.){3}[0-9]{1,3}$" $ip) -}}
{{- fail "matrixrtcLifecycle.livekit.nodeIp must be an IPv4 address" -}}
{{- end -}}
{{- range (splitList "." $ip) -}}
{{- if or (gt (int .) 255) (and (gt (len .) 1) (hasPrefix "0" .)) -}}
{{- fail "matrixrtcLifecycle.livekit.nodeIp has an invalid IPv4 octet" -}}
{{- end -}}
{{- end -}}
{{- $octets := splitList "." $ip -}}
{{- $first := int (index $octets 0) -}}
{{- $second := int (index $octets 1) -}}
{{- if or (eq $first 0) (eq $first 10) (eq $first 127) (ge $first 224) (and (eq $first 169) (eq $second 254)) (and (eq $first 172) (ge $second 16) (le $second 31)) (and (eq $first 192) (eq $second 168)) -}}
{{- fail "matrixrtcLifecycle.livekit.nodeIp must be public, not a private, loopback or multicast address" -}}
{{- end -}}
{{- if ne (int .Values.livekit.replicas) 1 -}}
{{- fail "matrixrtcLifecycle currently requires livekit.replicas=1 for its single operator-verified nodeIp" -}}
{{- end -}}
{{- end -}}
{{- end -}}

{{/*
Peer for the ingress controller in the call NetworkPolicies. Its namespace differs per cluster
(its own namespace, or the release namespace), so both are admitted; only the controller pods,
never a whole namespace. matrixrtcAuth.ingressControllerNamespace replaces "ingress-nginx";
the release namespace always stays.
*/}}
{{- define "oriso.matrixrtc.ingressControllerPeer" -}}
{{- $namespace := (.Values.matrixrtcAuth | default dict).ingressControllerNamespace | default "ingress-nginx" -}}
- namespaceSelector:
    matchExpressions:
      - key: kubernetes.io/metadata.name
        operator: In
        values: {{ list $namespace .Release.Namespace | uniq | toJson }}
  podSelector:
    matchLabels:
      app.kubernetes.io/name: ingress-nginx
      app.kubernetes.io/component: controller
{{- include "oriso.traefik.controllerPeer" . }}
{{- end -}}

{{/*
Traefik controller pods (traefik.controller), added next to ingress-nginx while
traefik.enabled is on (ORISO-Helm#667). Their namespace or the release namespace.
*/}}
{{/*
Egress to the Traefik controller pods on their websecure pod port, while traefik.enabled
is on. A pod that calls the public host (https://<domain>) is DNATed to a Traefik pod,
and NetworkPolicy is evaluated after DNAT: the port is websecure (8443), not 443.
Without it the MatrixRTC OpenID userinfo check is refused and every call fails with 503.
*/}}
{{- define "oriso.traefik.websecureEgress" -}}
{{- if eq (include "oriso.traefik.enabled" .) "true" }}
- to:
    {{- include "oriso.traefik.controllerPeer" . | nindent 4 }}
  ports:
    - protocol: TCP
      port: {{ int (dig "websecurePort" 8443 (.Values.traefik.controller | default dict)) }}
{{- end }}
{{- end -}}

{{- define "oriso.traefik.controllerPeer" -}}
{{- if eq (include "oriso.traefik.enabled" .) "true" }}
{{- $controller := .Values.traefik.controller | default dict }}
- namespaceSelector:
    matchExpressions:
      - key: kubernetes.io/metadata.name
        operator: In
        values: {{ list ($controller.namespace | default .Release.Namespace) .Release.Namespace | uniq | toJson }}
  podSelector:
    matchLabels:
      {{- toYaml $controller.podLabels | nindent 6 }}
{{- end }}
{{- end -}}

{{/*
Moderator removal from a running group call (ORISO-Admin#1518): UserService asks
the policy gateway to remove a banned person's LiveKit participants. Missing
configuration is disabled; an explicit non-boolean fails.
*/}}
{{- define "oriso.matrixrtcEviction.enabled" -}}
{{- $cfg := .Values.matrixrtcEviction | default dict -}}
{{- $enabled := false -}}
{{- if hasKey $cfg "enabled" -}}
{{- $enabled = $cfg.enabled -}}
{{- end -}}
{{- if not (kindIs "bool" $enabled) -}}
{{- fail "matrixrtcEviction.enabled must be a boolean" -}}
{{- end -}}
{{- $enabled | toString -}}
{{- end -}}

{{/* In-cluster address of the call policy gateway, for UserService's lifecycle and eviction calls.
     Falls back to the chart's own gateway Service: environment values files may omit it. */}}
{{- define "oriso.matrixrtcAuth.gatewayUrl" -}}
{{- (.Values.matrixrtcAuth | default dict).gatewayInternalUrl | default "http://matrixrtc-auth-policy-gateway:3010" -}}
{{- end -}}

{{/*
LiveKit RoomService address the gateway uses to remove a banned participant.
The gateway NetworkPolicy admits only the chart's own LiveKit (app=livekit,
plus matrixrtcAuth.livekitNodeCidrs) on port 7880, so only an address that
reaches exactly that is accepted; anything else would render but be dropped.
*/}}
{{- define "oriso.matrixrtcEviction.livekitUrl" -}}
{{- $url := required "matrixrtcEviction.livekitRoomServiceUrl is required" (.Values.matrixrtcEviction | default dict).livekitRoomServiceUrl -}}
{{- $clusterDomain := (.Values.global | default dict).clusterDomain | default "cluster.local" -}}
{{- if not (regexMatch (printf "^http://livekit(\\.%s(\\.svc(\\.%s)?)?)?:7880/?$" (regexQuoteMeta .Release.Namespace) (regexQuoteMeta $clusterDomain)) $url) -}}
{{- fail (printf "matrixrtcEviction.livekitRoomServiceUrl %q must address the chart's LiveKit Service on port 7880 (for example http://livekit:7880); the gateway NetworkPolicy admits nothing else" $url) -}}
{{- end -}}
{{- $url -}}
{{- end -}}
