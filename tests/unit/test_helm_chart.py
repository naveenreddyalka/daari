"""Helm chart stays aligned with the packaged release (#476)."""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest
import yaml

from daari import __version__

ROOT = Path(__file__).resolve().parents[2]
CHART = ROOT / "deploy" / "helm" / "daari"
VALUES = CHART / "values.yaml"
CHART_YAML = CHART / "Chart.yaml"
NOTES = CHART / "templates" / "NOTES.txt"


def _load_yaml(path: Path) -> dict:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def _helm_template(*set_args: str) -> str:
    cmd = ["helm", "template", "daari", str(CHART), *set_args]
    result = subprocess.run(cmd, check=True, capture_output=True, text=True)
    return result.stdout


@pytest.fixture(scope="module")
def helm_available() -> None:
    try:
        subprocess.run(["helm", "version"], check=True, capture_output=True)
    except (FileNotFoundError, subprocess.CalledProcessError) as exc:
        pytest.skip(f"helm not available: {exc}")


class TestHelmChartReleasePin:
    def test_image_tag_and_app_version_match_package(self) -> None:
        chart = _load_yaml(CHART_YAML)
        values = _load_yaml(VALUES)
        assert chart["appVersion"] == __version__
        assert str(values["image"]["tag"]) == __version__

    def test_image_digest_empty_by_default(self) -> None:
        values = _load_yaml(VALUES)
        assert values["image"].get("digest") in (None, "")


class TestHelmImageDigest:
    def test_digest_unset_uses_repository_tag(self, helm_available: None) -> None:
        rendered = _helm_template()
        dep = _docs_by_kind(rendered)["Deployment"][0]
        image = dep["spec"]["template"]["spec"]["containers"][0]["image"]
        assert "@" not in image
        assert image == f"ghcr.io/naveenreddyalka/daari:{__version__}"
        assert f":{__version__}" in image

    def test_digest_set_wins_over_tag_on_deployment_and_cronjob(
        self, helm_available: None
    ) -> None:
        digest = "sha256:deadbeefcafef00d0123456789abcdef0123456789abcdef0123456789abcdef"
        rendered = _helm_template(
            "--set",
            f"image.digest={digest}",
            "--set",
            "backup.enabled=true",
            "--set",
            "backup.encryptSecret.name=daari-backup",
        )
        docs = _docs_by_kind(rendered)
        dep_image = docs["Deployment"][0]["spec"]["template"]["spec"]["containers"][0][
            "image"
        ]
        cron_image = docs["CronJob"][0]["spec"]["jobTemplate"]["spec"]["template"][
            "spec"
        ]["containers"][0]["image"]
        expected = f"ghcr.io/naveenreddyalka/daari@{digest}"
        assert dep_image == expected
        assert cron_image == expected
        assert "@sha256:" in dep_image
        assert f":{__version__}" not in dep_image

    def test_notes_mention_digest_when_pinned(self, helm_available: None) -> None:
        digest = "sha256:deadbeefcafef00d0123456789abcdef0123456789abcdef0123456789abcdef"
        notes = _helm_notes("--set", f"image.digest={digest}")
        assert "@sha256:" in notes or digest in notes
        assert "digest" in notes.lower() or "pinned" in notes.lower()

    def test_values_comment_warns_about_sqlite_split_brain(self) -> None:
        text = VALUES.read_text(encoding="utf-8")
        assert re.search(r"per-pod|split", text, re.I)
        assert "postgres.enabled" in text
        assert "batches" in text.lower() or "SQLite" in text

    def test_notes_txt_documents_multi_replica_sqlite_warning(self) -> None:
        text = NOTES.read_text(encoding="utf-8")
        assert "daari.fleetSqliteWarning" in text
        assert "per-pod SQLite" in text
        assert "DAARI_BATCHES__BACKEND" in text

    def test_notes_txt_documents_servicemonitor_and_org_pool(self) -> None:
        text = NOTES.read_text(encoding="utf-8")
        assert ".Values.serviceMonitor.enabled" in text
        assert "/metrics" in text
        assert "bearerTokenSecret" in text
        assert ".Values.orgPool.enabled" in text
        assert ".Values.orgPool.baseUrl" in text
        assert "DAARI_ROUTING__ORG_POOL" in text


def _helm_notes(*set_args: str) -> str:
    """Render NOTES.txt (helm template skips NOTES; wrap via tpl + ConfigMap)."""
    import shutil
    import tempfile

    with tempfile.TemporaryDirectory() as tmp:
        dest = Path(tmp) / "daari"
        shutil.copytree(CHART, dest)
        notes_src = dest / "templates" / "NOTES.txt"
        notes_body = notes_src.read_text(encoding="utf-8")
        notes_src.unlink()
        (dest / "notes-body.txt").write_text(notes_body, encoding="utf-8")
        (dest / "templates" / "notes-render.yaml").write_text(
            "\n".join(
                [
                    "apiVersion: v1",
                    "kind: ConfigMap",
                    "metadata:",
                    "  name: daari-notes-render",
                    "data:",
                    "  notes: |",
                    '{{ tpl (.Files.Get "notes-body.txt") . | indent 4 }}',
                    "",
                ]
            ),
            encoding="utf-8",
        )
        cmd = ["helm", "template", "daari", str(dest), *set_args]
        result = subprocess.run(cmd, check=True, capture_output=True, text=True)
        block = result.stdout.split("name: daari-notes-render")[-1]
        lines: list[str] = []
        in_notes = False
        for line in block.splitlines():
            if line.startswith("  notes:"):
                in_notes = True
                continue
            if in_notes:
                if line.startswith("    "):
                    lines.append(line[4:])
                elif line.strip() == "":
                    lines.append("")
                else:
                    break
        return "\n".join(lines)


class TestHelmNotesAndFleetEnv:
    def test_annotation_warns_when_multi_replica_without_postgres(
        self, helm_available: None
    ) -> None:
        rendered = _helm_template(
            "--set",
            "replicaCount=2",
            "--set",
            "autoscaling.enabled=false",
            "--set",
            "postgres.enabled=false",
        )
        assert "daari.dev/fleet-sqlite-warning" in rendered
        assert "per-pod SQLite" in rendered

    def test_annotation_warns_when_hpa_min_without_postgres(self, helm_available: None) -> None:
        rendered = _helm_template(
            "--set",
            "replicaCount=1",
            "--set",
            "autoscaling.enabled=true",
            "--set",
            "autoscaling.minReplicas=2",
            "--set",
            "postgres.enabled=false",
        )
        assert "daari.dev/fleet-sqlite-warning" in rendered

    def test_annotation_absent_when_postgres_enabled(self, helm_available: None) -> None:
        rendered = _helm_template(
            "--set",
            "replicaCount=2",
            "--set",
            "postgres.enabled=true",
            "--set",
            "postgres.url=postgresql://daari:daari@postgres:5432/daari",
        )
        assert "daari.dev/fleet-sqlite-warning" not in rendered

    def test_defaults_are_single_replica(self, helm_available: None) -> None:
        rendered = _helm_template()
        assert "daari.dev/fleet-sqlite-warning" not in rendered
        assert re.search(r"name: DAARI_FLEET_REPLICAS\s+value: \"1\"", rendered)

    def test_deployment_sets_fleet_replicas_and_postgres_backends(
        self, helm_available: None
    ) -> None:
        rendered = _helm_template(
            "--set",
            "replicaCount=2",
            "--set",
            "autoscaling.enabled=false",
            "--set",
            "postgres.enabled=true",
            "--set",
            "postgres.url=postgresql://daari:daari@postgres:5432/daari",
        )
        assert "DAARI_FLEET_REPLICAS" in rendered
        assert re.search(r"name: DAARI_BATCHES__BACKEND\s+value: postgres", rendered)
        assert re.search(r"name: DAARI_FILES__BACKEND\s+value: postgres", rendered)
        assert re.search(r"name: DAARI_RESPONSES__BACKEND\s+value: postgres", rendered)
        assert re.search(r"name: DAARI_ENTERPRISE__AUDIT_BACKEND\s+value: postgres", rendered)
        assert re.search(r"name: DAARI_SERVER__VIRTUAL_KEYS__BACKEND\s+value: postgres", rendered)
        assert re.search(r"name: DAARI_OBSERVABILITY__BACKEND\s+value: postgres", rendered)
        assert re.search(
            r"name: DAARI_OBSERVABILITY__REQUEST_LOG__BACKEND\s+value: postgres",
            rendered,
        )


class TestHelmGracefulRollout:
    def test_defaults_render_grace_prestop_and_strategy(self, helm_available: None) -> None:
        rendered = _helm_template()
        assert "terminationGracePeriodSeconds: 60" in rendered
        assert "preStop:" in rendered
        assert "sleep 5" in rendered
        assert "maxUnavailable: 0" in rendered
        assert "maxSurge: 1" in rendered
        assert "DAARI_SERVER__GRACEFUL_TIMEOUT_SECONDS" in rendered
        assert re.search(
            r"name: DAARI_SERVER__GRACEFUL_TIMEOUT_SECONDS\s+value: \"30\"",
            rendered,
        )
        values = _load_yaml(VALUES)
        assert values["terminationGracePeriodSeconds"] == 60
        assert values["gracefulTimeoutSeconds"] == 30
        assert values["lifecycle"]["preStopSleepSeconds"] == 5
        assert values["strategy"]["rollingUpdate"]["maxUnavailable"] == 0
        # Keep kubelet kill window above app grace + preStop.
        assert (
            values["terminationGracePeriodSeconds"]
            > values["gracefulTimeoutSeconds"] + values["lifecycle"]["preStopSleepSeconds"]
        )

    def test_prestop_omitted_when_sleep_zero(self, helm_available: None) -> None:
        rendered = _helm_template("--set", "lifecycle.preStopSleepSeconds=0")
        assert "preStop:" not in rendered
        assert "terminationGracePeriodSeconds: 60" in rendered
        assert "DAARI_SERVER__GRACEFUL_TIMEOUT_SECONDS" in rendered


class TestHelmSecurityAndPdb:
    def test_defaults_render_security_contexts_and_writable_mounts(
        self, helm_available: None
    ) -> None:
        rendered = _helm_template()
        assert "runAsNonRoot: true" in rendered
        assert "runAsUser: 1000" in rendered
        assert "readOnlyRootFilesystem: true" in rendered
        assert "allowPrivilegeEscalation: false" in rendered
        assert "drop:" in rendered
        assert "ALL" in rendered
        assert "mountPath: /home/daari/.daari" in rendered
        assert "mountPath: /tmp" in rendered
        assert "kind: PodDisruptionBudget" not in rendered
        values = _load_yaml(VALUES)
        assert values["podSecurityContext"]["runAsNonRoot"] is True
        assert values["securityContext"]["readOnlyRootFilesystem"] is True
        assert values["podDisruptionBudget"]["enabled"] is False

    def test_pdb_renders_when_enabled(self, helm_available: None) -> None:
        rendered = _helm_template(
            "--set",
            "podDisruptionBudget.enabled=true",
            "--set",
            "podDisruptionBudget.minAvailable=2",
        )
        assert "kind: PodDisruptionBudget" in rendered
        assert "minAvailable: 2" in rendered

    def test_pdb_prefers_max_unavailable_when_set(self, helm_available: None) -> None:
        rendered = _helm_template(
            "--set",
            "podDisruptionBudget.enabled=true",
            "--set",
            "podDisruptionBudget.maxUnavailable=1",
        )
        assert "kind: PodDisruptionBudget" in rendered
        assert "maxUnavailable: 1" in rendered
        assert "minAvailable:" not in rendered.split("kind: PodDisruptionBudget")[1]


class TestHelmServiceMonitor:
    def test_servicemonitor_absent_by_default(self, helm_available: None) -> None:
        rendered = _helm_template()
        assert "kind: ServiceMonitor" not in rendered
        values = _load_yaml(VALUES)
        assert values["serviceMonitor"]["enabled"] is False

    def test_servicemonitor_scrapes_metrics_when_enabled(self, helm_available: None) -> None:
        rendered = _helm_template("--set", "serviceMonitor.enabled=true")
        assert "kind: ServiceMonitor" in rendered
        assert "apiVersion: monitoring.coreos.com/v1" in rendered
        sm = rendered.split("kind: ServiceMonitor")[1]
        assert "path: /metrics" in sm
        assert "port: http" in sm
        assert "app.kubernetes.io/name: daari" in sm
        assert "bearerTokenSecret" not in sm
        assert "authorization:" not in sm
        values = _load_yaml(VALUES)
        assert values["serviceMonitor"].get("bearerTokenSecret") in (None, {})

    def test_servicemonitor_bearer_token_secret_when_set(self, helm_available: None) -> None:
        rendered = _helm_template(
            "--set",
            "serviceMonitor.enabled=true",
            "--set",
            "serviceMonitor.bearerTokenSecret.name=daari-metrics-token",
            "--set",
            "serviceMonitor.bearerTokenSecret.key=token",
        )
        sm = rendered.split("kind: ServiceMonitor")[1]
        assert "path: /metrics" in sm
        assert re.search(
            r"authorization:\s+type:\s+Bearer\s+credentials:\s+"
            r"name:\s+daari-metrics-token\s+key:\s+token",
            sm,
        ) or (
            "bearerTokenSecret:" in sm and "name: daari-metrics-token" in sm and "key: token" in sm
        )

    def test_servicemonitor_targets_metrics_port_when_set(self, helm_available: None) -> None:
        """Private scrape listener needs no bearer (#602)."""
        rendered = _helm_template(
            "--set",
            "serviceMonitor.enabled=true",
            "--set",
            "observability.metricsPort=9090",
            "--set",
            "serviceMonitor.bearerTokenSecret.name=daari-metrics-token",
            "--set",
            "serviceMonitor.bearerTokenSecret.key=token",
        )
        sm = rendered.split("kind: ServiceMonitor")[1]
        assert "port: metrics" in sm
        assert "path: /metrics" in sm
        assert "authorization:" not in sm
        assert "bearerTokenSecret:" not in sm


# Exact metric names from daari/observability/prometheus.py — rename fails CI.
_PROMETHEUS_RULE_METRICS = (
    "daari_backend_up",
    "daari_team_budget_remaining_usd",
    "daari_team_budget_limit_usd",
    "daari_errors_total",
    "daari_rate_limit_queued",
    "daari_guardrail_trips_total",
    "daari_virtual_keys",
    "daari_cache_invalidate_total",
    "daari_schema_ok",
    "daari_systemone_breaker_total",
    "daari_breaker_state",
    "daari_soft_warnings_total",
    "daari_anthropic_enforced_profiles",
    "daari_responses_webhooks_total",
    "daari_org_enforcement_webhooks_total",
    "daari_at_rest_decrypt_failures_total",
    "daari_responses_jobs_reclaimed_total",
    "daari_offline_egress_refused_total",
)


class TestHelmGrafanaDashboard:
    def test_grafana_dashboard_absent_by_default(self, helm_available: None) -> None:
        rendered = _helm_template()
        assert "grafana-dashboard" not in rendered
        assert "daari-dashboard.json" not in rendered
        values = _load_yaml(VALUES)
        assert values["grafanaDashboard"]["enabled"] is False
        assert values["grafanaDashboard"]["labels"]["grafana_dashboard"] == "1"

    def test_grafana_dashboard_configmap_when_enabled(self, helm_available: None) -> None:
        rendered = _helm_template("--set", "grafanaDashboard.enabled=true")
        assert "kind: ConfigMap" in rendered
        assert "daari-dashboard.json" in rendered
        assert '"title": "daari"' in rendered or '"title": "daari"' in rendered.replace(
            "\n", ""
        )
        assert "Requests by tier" in rendered
        assert "daari-overview" in rendered
        assert 'grafana_dashboard: "1"' in rendered or "grafana_dashboard: '1'" in rendered
        chart_file = CHART / "files" / "grafana" / "daari-dashboard.json"
        source = ROOT / "deploy" / "grafana" / "daari-dashboard.json"
        assert chart_file.read_text(encoding="utf-8") == source.read_text(encoding="utf-8")

    def test_grafana_dashboard_custom_labels(self, helm_available: None) -> None:
        rendered = _helm_template(
            "--set",
            "grafanaDashboard.enabled=true",
            "--set",
            "grafanaDashboard.labels.grafana_dashboard=1",
            "--set",
            "grafanaDashboard.labels.release=kube-prometheus-stack",
        )
        assert "release: kube-prometheus-stack" in rendered


class TestHelmPrometheusRules:
    def test_prometheusrule_absent_by_default(self, helm_available: None) -> None:
        rendered = _helm_template()
        assert "kind: PrometheusRule" not in rendered
        values = _load_yaml(VALUES)
        assert values["prometheusRules"]["enabled"] is False

    def test_prometheusrule_pack_when_enabled(self, helm_available: None) -> None:
        rendered = _helm_template("--set", "prometheusRules.enabled=true")
        assert "kind: PrometheusRule" in rendered
        assert "apiVersion: monitoring.coreos.com/v1" in rendered
        docs = _docs_by_kind(rendered)
        rule = docs["PrometheusRule"][0]
        groups = rule["spec"]["groups"]
        assert groups
        all_expr = "\n".join(
            alert.get("expr", "")
            for group in groups
            for alert in group.get("rules") or []
        )
        for metric in _PROMETHEUS_RULE_METRICS:
            assert metric in all_expr, f"missing metric {metric} in alert exprs"
        alert_names = {
            alert["alert"]
            for group in groups
            for alert in group.get("rules") or []
            if "alert" in alert
        }
        assert "DaariBackendDown" in alert_names
        assert "DaariBudgetLow" in alert_names
        assert "DaariErrorRateHigh" in alert_names
        assert "DaariAdmissionQueueDeep" in alert_names
        assert "DaariGuardrailTripSpike" in alert_names
        assert "DaariKeysExpiringSoon" in alert_names
        assert "DaariCacheInvalidateErrors" in alert_names
        assert "DaariSchemaLagged" in alert_names
        assert "DaariSystemoneBreakerSpike" in alert_names
        assert "DaariServiceTierDegraded" in alert_names
        assert "DaariAnthropicSamplingStripped" in alert_names
        assert "DaariAnthropicDocumentStripped" in alert_names
        assert "DaariAnthropicCitationsStripped" in alert_names
        assert "DaariAnthropicEnforcedProfiles" in alert_names
        assert "DaariResponsesWebhooksErrors" in alert_names
        assert "DaariOrgEnforcementWebhooksErrors" in alert_names
        assert "DaariAtRestDecryptFailures" in alert_names
        assert "DaariResponsesJobsReclaimed" in alert_names
        assert "service_tier_degraded" in all_expr
        assert "anthropic_sampling_stripped" in all_expr
        assert "anthropic_document_stripped" in all_expr
        assert "anthropic_citations_stripped" in all_expr
        assert 'result="error"' in all_expr
        for group in groups:
            for alert in group.get("rules") or []:
                if "alert" not in alert:
                    continue
                labels = alert.get("labels") or {}
                annotations = alert.get("annotations") or {}
                assert "severity" in labels
                assert annotations.get("runbook_url") or annotations.get("description")

    def test_prometheusrule_thresholds_from_values(self, helm_available: None) -> None:
        rendered = _helm_template(
            "--set",
            "prometheusRules.enabled=true",
            "--set",
            "prometheusRules.budget.fraction=0.25",
            "--set",
            "prometheusRules.queue.threshold=42",
            "--set",
            "prometheusRules.errors.rateThreshold=0.2",
            "--set",
            "prometheusRules.guardrails.rateThreshold=3",
            "--set",
            "prometheusRules.cacheInvalidate.rateThreshold=0.2",
            "--set",
            "prometheusRules.backend.for=2m",
        )
        pr = rendered.split("kind: PrometheusRule")[1]
        assert "0.25" in pr
        assert "42" in pr
        assert "0.2" in pr
        assert "3" in pr
        assert "for: 2m" in pr
        assert 'result="error"' in pr or 'result=\\"error\\"' in pr or "result=\"error\"" in pr
        values = _load_yaml(VALUES)
        pr_vals = values["prometheusRules"]
        assert pr_vals["budget"]["fraction"] == 0.1
        assert pr_vals["queue"]["threshold"] == 10
        assert pr_vals["cacheInvalidate"]["rateThreshold"] == 0.05


class TestHelmMetricsPort:
    def test_metrics_port_off_by_default(self, helm_available: None) -> None:
        rendered = _helm_template()
        assert "DAARI_OBSERVABILITY__METRICS_PORT" not in rendered
        assert "name: metrics" not in rendered
        values = _load_yaml(VALUES)
        assert int(values.get("observability", {}).get("metricsPort") or 0) == 0

    def test_metrics_port_wires_env_container_and_service(self, helm_available: None) -> None:
        rendered = _helm_template("--set", "observability.metricsPort=9090")
        assert re.search(r'name: DAARI_OBSERVABILITY__METRICS_PORT\s+value: "9090"', rendered)
        assert re.search(r"name: metrics\s+containerPort: 9090", rendered) or (
            "containerPort: 9090" in rendered and "name: metrics" in rendered
        )
        svc = rendered.split("kind: Service")[1].split("---")[0]
        assert "name: metrics" in svc
        assert "port: 9090" in svc
        assert "targetPort: metrics" in svc


class TestHelmOtlpLogs:
    def test_otlp_logs_absent_by_default(self, helm_available: None) -> None:
        rendered = _helm_template()
        assert "DAARI_OBSERVABILITY__OTLP_LOGS" not in rendered
        assert "OTEL_EXPORTER_OTLP_ENDPOINT" not in rendered
        values = _load_yaml(VALUES)
        obs = values["observability"]
        assert obs["otlpLogs"] is False
        assert obs["otlpEndpoint"] == ""

    def test_otlp_logs_and_endpoint_when_set(self, helm_available: None) -> None:
        rendered = _helm_template(
            "--set",
            "observability.otlpLogs=true",
            "--set",
            "observability.otlpEndpoint=http://otel-collector:4318",
        )
        assert re.search(
            r'name: DAARI_OBSERVABILITY__OTLP_LOGS\s+value: "true"',
            rendered,
        )
        assert re.search(
            r'name: OTEL_EXPORTER_OTLP_ENDPOINT\s+value: "http://otel-collector:4318"',
            rendered,
        )


class TestHelmOrgPool:
    def test_org_pool_env_absent_by_default(self, helm_available: None) -> None:
        rendered = _helm_template()
        assert "DAARI_ROUTING__ORG_POOL__ENABLED" not in rendered
        assert "DAARI_ROUTING__ORG_POOL__BASE_URL" not in rendered
        values = _load_yaml(VALUES)
        assert values["orgPool"]["enabled"] is False

    def test_org_pool_env_when_enabled(self, helm_available: None) -> None:
        rendered = _helm_template(
            "--set",
            "orgPool.enabled=true",
            "--set",
            "orgPool.baseUrl=http://gpu-pool:11434",
        )
        assert re.search(r'name: DAARI_ROUTING__ORG_POOL__ENABLED\s+value: "true"', rendered)
        assert re.search(
            r'name: DAARI_ROUTING__ORG_POOL__BASE_URL\s+value: "http://gpu-pool:11434"',
            rendered,
        )


class TestHelmSessionAffinityAndPolicySync:
    def test_affinity_and_policy_sync_absent_by_default(self, helm_available: None) -> None:
        rendered = _helm_template()
        assert "DAARI_ROUTING__SESSION_AFFINITY" not in rendered
        assert "DAARI_ROUTING__SESSION_AFFINITY_TTL_SECONDS" not in rendered
        assert "DAARI_ENTERPRISE__POLICY_SYNC_URL" not in rendered
        assert "DAARI_ENTERPRISE__CONFIG_SIGNING_SECRET" not in rendered
        values = _load_yaml(VALUES)
        assert values["routing"]["sessionAffinity"] is False
        assert values["routing"]["sessionAffinityTtlSeconds"] == 1800
        assert values["enterprise"]["policySync"]["url"] == ""
        assert values["enterprise"]["policySync"]["signingSecret"] == {}

    def test_session_affinity_env_when_enabled(self, helm_available: None) -> None:
        rendered = _helm_template(
            "--set",
            "routing.sessionAffinity=true",
            "--set",
            "routing.sessionAffinityTtlSeconds=900",
        )
        assert re.search(r'name: DAARI_ROUTING__SESSION_AFFINITY\s+value: "true"', rendered)
        assert re.search(
            r'name: DAARI_ROUTING__SESSION_AFFINITY_TTL_SECONDS\s+value: "900"',
            rendered,
        )

    def test_policy_sync_url_and_signing_secret(self, helm_available: None) -> None:
        rendered = _helm_template(
            "--set",
            "enterprise.policySync.url=https://policy.example.com/org",
            "--set",
            "enterprise.policySync.signingSecret.name=daari-policy",
            "--set",
            "enterprise.policySync.signingSecret.key=hmac",
        )
        assert re.search(
            r'name: DAARI_ENTERPRISE__POLICY_SYNC_URL\s+value: "https://policy.example.com/org"',
            rendered,
        )
        assert "DAARI_ENTERPRISE__CONFIG_SIGNING_SECRET" in rendered
        assert 'name: "daari-policy"' in rendered
        assert 'key: "hmac"' in rendered

    def test_notes_document_affinity_and_policy_sync(self, helm_available: None) -> None:
        text = NOTES.read_text(encoding="utf-8")
        assert "routing.sessionAffinity" in text or "SESSION_AFFINITY" in text
        assert "policySync" in text or "POLICY_SYNC" in text
        notes = _helm_notes(
            "--set",
            "routing.sessionAffinity=true",
            "--set",
            "enterprise.policySync.url=https://policy.example.com/org",
            "--set",
            "enterprise.policySync.signingSecret.name=daari-policy",
        )
        assert "Session affinity enabled" in notes
        assert "DAARI_ROUTING__SESSION_AFFINITY" in notes
        assert "Policy sync" in notes
        assert "https://policy.example.com/org" in notes
        assert "daari-policy" in notes


class TestHelmOllamaBaseUrl:
    def test_ollama_base_url_absent_by_default(self, helm_available: None) -> None:
        rendered = _helm_template()
        assert "DAARI_OLLAMA__BASE_URL" not in rendered
        values = _load_yaml(VALUES)
        assert values["ollama"]["baseUrl"] == ""

    def test_ollama_base_url_when_set(self, helm_available: None) -> None:
        rendered = _helm_template(
            "--set",
            "ollama.baseUrl=http://ollama.internal:11434",
        )
        assert re.search(
            r'name: DAARI_OLLAMA__BASE_URL\s+value: "http://ollama.internal:11434"',
            rendered,
        )


class TestHelmSystemone:
    def test_systemone_env_absent_by_default(self, helm_available: None) -> None:
        rendered = _helm_template()
        assert "DAARI_SYSTEMONE__BASE_URL" not in rendered
        assert "DAARI_SYSTEMONE__ENABLED" not in rendered
        assert "DAARI_SYSTEMONE__API_KEY" not in rendered
        values = _load_yaml(VALUES)
        assert values["systemone"]["baseUrl"] == ""
        assert values["systemone"]["enabled"] is True
        assert values["systemone"]["apiKeySecret"] == {}

    def test_systemone_base_url_when_set(self, helm_available: None) -> None:
        rendered = _helm_template(
            "--set",
            "systemone.baseUrl=http://vllm.internal:8000",
        )
        assert re.search(
            r'name: DAARI_SYSTEMONE__BASE_URL\s+value: "http://vllm.internal:8000"',
            rendered,
        )

    def test_systemone_enabled_false_renders_env(self, helm_available: None) -> None:
        rendered = _helm_template("--set", "systemone.enabled=false")
        assert re.search(
            r'name: DAARI_SYSTEMONE__ENABLED\s+value: "false"',
            rendered,
        )

    def test_systemone_api_key_secret_when_set(self, helm_available: None) -> None:
        rendered = _helm_template(
            "--set",
            "systemone.apiKeySecret.name=daari-systemone",
            "--set",
            "systemone.apiKeySecret.key=token",
        )
        assert "DAARI_SYSTEMONE__API_KEY" in rendered
        assert 'name: "daari-systemone"' in rendered
        assert 'key: "token"' in rendered
        assert re.search(
            r"name: DAARI_SYSTEMONE__API_KEY\s+valueFrom:\s+secretKeyRef:",
            rendered,
        )

    def test_networkpolicy_egress_local_backends_when_systemone_set(
        self, helm_available: None
    ) -> None:
        rendered = _helm_template(
            "--set",
            "networkPolicy.enabled=true",
            "--set",
            "systemone.baseUrl=http://vllm:8000",
        )
        np = _docs_by_kind(rendered)["NetworkPolicy"][0]
        egress_ports = {
            (p.get("protocol"), p.get("port"))
            for rule in np["spec"]["egress"]
            for p in rule.get("ports") or []
        }
        assert ("TCP", 8000) in egress_ports


class TestHelmAsrBaseUrl:
    def test_asr_base_url_absent_by_default(self, helm_available: None) -> None:
        rendered = _helm_template()
        assert "DAARI_ASR__BASE_URL" not in rendered
        values = _load_yaml(VALUES)
        assert values["asr"]["baseUrl"] == ""

    def test_asr_base_url_when_set(self, helm_available: None) -> None:
        rendered = _helm_template(
            "--set",
            "asr.baseUrl=http://whisper.internal:8000/v1",
        )
        assert re.search(
            r'name: DAARI_ASR__BASE_URL\s+value: "http://whisper.internal:8000/v1"',
            rendered,
        )


class TestHelmAsrFrontierFallback:
    def test_asr_frontier_fallback_absent_by_default(self, helm_available: None) -> None:
        rendered = _helm_template()
        assert "DAARI_ASR__FRONTIER_FALLBACK" not in rendered
        values = _load_yaml(VALUES)
        assert values["asr"]["frontierFallback"] is False

    def test_asr_frontier_fallback_when_enabled(self, helm_available: None) -> None:
        rendered = _helm_template("--set", "asr.frontierFallback=true")
        assert re.search(
            r'name: DAARI_ASR__FRONTIER_FALLBACK\s+value: "true"',
            rendered,
        )


class TestHelmTtsBaseUrl:
    def test_tts_base_url_absent_by_default(self, helm_available: None) -> None:
        rendered = _helm_template()
        assert "DAARI_TTS__BASE_URL" not in rendered
        values = _load_yaml(VALUES)
        assert values["tts"]["baseUrl"] == ""

    def test_tts_base_url_when_set(self, helm_available: None) -> None:
        rendered = _helm_template(
            "--set",
            "tts.baseUrl=http://kokoro.internal:8880/v1",
        )
        assert re.search(
            r'name: DAARI_TTS__BASE_URL\s+value: "http://kokoro.internal:8880/v1"',
            rendered,
        )


class TestHelmTtsModelVoice:
    def test_tts_model_voice_absent_by_default(self, helm_available: None) -> None:
        rendered = _helm_template()
        assert "DAARI_TTS__MODEL" not in rendered
        assert "DAARI_TTS__VOICE" not in rendered
        values = _load_yaml(VALUES)
        assert values["tts"]["model"] == ""
        assert values["tts"]["voice"] == ""

    def test_tts_model_voice_when_set(self, helm_available: None) -> None:
        rendered = _helm_template(
            "--set",
            "tts.model=kokoro",
            "--set",
            "tts.voice=af_bella",
        )
        assert re.search(r'name: DAARI_TTS__MODEL\s+value: "kokoro"', rendered)
        assert re.search(r'name: DAARI_TTS__VOICE\s+value: "af_bella"', rendered)


class TestHelmAsrModel:
    def test_asr_model_absent_by_default(self, helm_available: None) -> None:
        rendered = _helm_template()
        assert "DAARI_ASR__MODEL" not in rendered
        values = _load_yaml(VALUES)
        assert values["asr"]["model"] == ""

    def test_asr_model_when_set(self, helm_available: None) -> None:
        rendered = _helm_template("--set", "asr.model=ggml-base")
        assert re.search(r'name: DAARI_ASR__MODEL\s+value: "ggml-base"', rendered)


class TestHelmRequestDeadlineAndRetention:
    def test_deadline_and_request_log_absent_by_default(self, helm_available: None) -> None:
        rendered = _helm_template()
        assert "DAARI_UPSTREAM__REQUEST_DEADLINE_SECONDS" not in rendered
        assert "DAARI_OBSERVABILITY__RETENTION__REQUEST_LOG_DAYS" not in rendered
        values = _load_yaml(VALUES)
        assert values["upstream"]["requestDeadlineSeconds"] in ("", None)
        assert values["observability"]["retention"]["requestLogDays"] in ("", None)

    def test_deadline_and_request_log_when_set(self, helm_available: None) -> None:
        rendered = _helm_template(
            "--set",
            "upstream.requestDeadlineSeconds=120",
            "--set",
            "observability.retention.requestLogDays=30",
        )
        assert re.search(
            r'name: DAARI_UPSTREAM__REQUEST_DEADLINE_SECONDS\s+value: "120"',
            rendered,
        )
        assert re.search(
            r'name: DAARI_OBSERVABILITY__RETENTION__REQUEST_LOG_DAYS\s+value: "30"',
            rendered,
        )


class TestHelmNotesServiceMonitorAndOrgPool:
    def test_notes_omit_servicemonitor_and_org_pool_by_default(self, helm_available: None) -> None:
        notes = _helm_notes()
        assert "ServiceMonitor enabled" not in notes
        assert "Org pool enabled" not in notes

    def test_notes_servicemonitor_scrape_and_bearer_hint(self, helm_available: None) -> None:
        notes = _helm_notes("--set", "serviceMonitor.enabled=true")
        assert "ServiceMonitor enabled" in notes
        assert "/metrics" in notes
        assert "bearerTokenSecret" in notes
        assert "Bearer" in notes

    def test_notes_org_pool_echoes_base_url(self, helm_available: None) -> None:
        notes = _helm_notes(
            "--set",
            "orgPool.enabled=true",
            "--set",
            "orgPool.baseUrl=http://gpu-pool:11434",
        )
        assert "Org pool enabled" in notes
        assert "DAARI_ROUTING__ORG_POOL__ENABLED" in notes
        assert "http://gpu-pool:11434" in notes


class TestHelmBackupCronJob:
    def test_cronjob_absent_by_default(self, helm_available: None) -> None:
        rendered = _helm_template()
        assert "kind: CronJob" not in rendered
        assert "daari-backups" not in rendered
        values = _load_yaml(VALUES)
        assert values["backup"]["enabled"] is False
        assert values["backup"]["schedule"] == "0 2 * * *"
        assert values["backup"]["encrypt"] == "openssl"
        assert values["backup"]["retain"] == 7

    def test_cronjob_renders_when_enabled_with_encrypt_secret(self, helm_available: None) -> None:
        rendered = _helm_template(
            "--set",
            "backup.enabled=true",
            "--set",
            "backup.encryptSecret.name=daari-backup",
            "--set",
            "backup.encrypt=openssl",
            "--set",
            "backup.retain=5",
        )
        assert "kind: CronJob" in rendered
        assert "name: daari-backup" in rendered
        assert 'schedule: "0 2 * * *"' in rendered
        assert "daari backup create" in rendered
        assert "--encrypt openssl" in rendered
        assert "--consistent" not in rendered
        assert "secretKeyRef" in rendered
        assert 'name: "daari-backup"' in rendered
        assert 'key: "passphrase"' in rendered
        assert "kind: PersistentVolumeClaim" in rendered
        assert "name: daari-backups" in rendered
        assert "RETAIN=5" in rendered

    def test_cronjob_passes_consistent_when_postgres_enabled(self, helm_available: None) -> None:
        rendered = _helm_template(
            "--set",
            "backup.enabled=true",
            "--set",
            "backup.encryptSecret.name=daari-backup",
            "--set",
            "postgres.enabled=true",
        )
        assert "daari backup create" in rendered
        assert "--consistent" in rendered
        values = _load_yaml(VALUES)
        assert "consistent" in values["backup"]

    def test_cronjob_omits_consistent_when_disabled(self, helm_available: None) -> None:
        rendered = _helm_template(
            "--set",
            "backup.enabled=true",
            "--set",
            "backup.encryptSecret.name=daari-backup",
            "--set",
            "postgres.enabled=true",
            "--set",
            "backup.consistent=false",
        )
        assert "daari backup create" in rendered
        assert "--consistent" not in rendered

    def test_cronjob_refuses_encrypt_without_secret(self, helm_available: None) -> None:
        with pytest.raises(subprocess.CalledProcessError) as exc:
            _helm_template("--set", "backup.enabled=true", "--set", "backup.encrypt=openssl")
        assert "encryptSecret" in exc.value.stderr

    def test_values_document_backup_keys(self) -> None:
        text = VALUES.read_text(encoding="utf-8")
        assert "backup.schedule" in text or "schedule:" in text.split("backup:")[1]
        assert "encryptSecret" in text
        assert "passphraseKey" in text
        assert "retain:" in text.split("backup:")[1]


class TestHelmKedaRequestRate:
    def test_scaledobject_absent_by_default(self, helm_available: None) -> None:
        rendered = _helm_template()
        assert "kind: ScaledObject" not in rendered
        assert "keda.sh" not in rendered
        values = _load_yaml(VALUES)
        assert values["autoscaling"]["keda"]["enabled"] is False
        assert "kind: HorizontalPodAutoscaler" in rendered

    def test_enabled_render_has_query_threshold_and_cpu_hpa(self, helm_available: None) -> None:
        rendered = _helm_template("--set", "autoscaling.keda.enabled=true")
        assert "kind: ScaledObject" in rendered
        assert "apiVersion: keda.sh/v1alpha1" in rendered
        assert "sum(rate(daari_requests_total[1m]))" in rendered
        assert 'threshold: "50"' in rendered
        assert "kind: HorizontalPodAutoscaler" in rendered
        assert "averageUtilization: 70" in rendered
        assert "minReplicaCount: 1" in rendered

    def test_keda_min_above_one_without_postgres_is_refused(self, helm_available: None) -> None:
        with pytest.raises(subprocess.CalledProcessError) as exc:
            _helm_template(
                "--set",
                "autoscaling.keda.enabled=true",
                "--set",
                "autoscaling.keda.minReplicaCount=2",
                "--set",
                "postgres.enabled=false",
            )
        assert "postgres.enabled" in exc.value.stderr
        assert "minReplicaCount" in exc.value.stderr

    def test_keda_min_above_one_allowed_with_postgres(self, helm_available: None) -> None:
        rendered = _helm_template(
            "--set",
            "autoscaling.keda.enabled=true",
            "--set",
            "autoscaling.keda.minReplicaCount=2",
            "--set",
            "postgres.enabled=true",
        )
        assert "minReplicaCount: 2" in rendered
        assert "kind: HorizontalPodAutoscaler" in rendered


class TestHelmLocalPoolFrontierFallback:
    def test_frontier_fallback_absent_by_default(self, helm_available: None) -> None:
        rendered = _helm_template()
        assert "DAARI_ROUTING__LOCAL_POOL__FRONTIER_FALLBACK" not in rendered
        values = _load_yaml(VALUES)
        assert values["localPool"]["frontierFallback"] is False

    def test_frontier_fallback_when_enabled(self, helm_available: None) -> None:
        rendered = _helm_template(
            "--set",
            "localPool.frontierFallback=true",
        )
        assert re.search(
            r'name: DAARI_ROUTING__LOCAL_POOL__FRONTIER_FALLBACK\s+value: "true"',
            rendered,
        )


class TestHelmAuthRateLimitFrontier:
    def test_defaults_omit_auth_rate_frontier_env(self, helm_available: None) -> None:
        rendered = _helm_template()
        assert "DAARI_SERVER__API_KEY" not in rendered
        assert "DAARI_RATE_LIMIT__RPM" not in rendered
        assert "DAARI_FRONTIER__ENABLED" not in rendered
        assert "DAARI_FRONTIER_API_KEY" not in rendered
        values = _load_yaml(VALUES)
        assert values["server"]["apiKeySecret"] == {}
        assert values["rateLimit"]["enabled"] is False
        assert values["frontier"]["enabled"] is False

    def test_secrets_and_rate_limit_env_render(self, helm_available: None) -> None:
        rendered = _helm_template(
            "--set",
            "server.apiKeySecret.name=daari-master",
            "--set",
            "server.apiKeySecret.key=api-key",
            "--set",
            "rateLimit.enabled=true",
            "--set",
            "rateLimit.rpm=120",
            "--set",
            "rateLimit.tpm=50000",
            "--set",
            "rateLimit.redisUrl=redis://rl:6379/1",
            "--set",
            "frontier.enabled=true",
            "--set",
            "frontier.apiKeySecret.name=daari-frontier",
            "--set",
            "frontier.apiKeySecret.key=token",
        )
        assert "DAARI_SERVER__API_KEY" in rendered
        assert 'name: "daari-master"' in rendered
        assert 'key: "api-key"' in rendered
        assert re.search(r"name: DAARI_RATE_LIMIT__RPM\s+value: \"120\"", rendered)
        assert re.search(r"name: DAARI_RATE_LIMIT__TPM\s+value: \"50000\"", rendered)
        assert re.search(r"name: DAARI_CACHE__BACKEND\s+value: redis", rendered)
        assert "redis://rl:6379/1" in rendered
        assert re.search(r"name: DAARI_FRONTIER__ENABLED\s+value: \"true\"", rendered)
        assert "DAARI_FRONTIER_API_KEY" in rendered
        assert 'name: "daari-frontier"' in rendered
        assert 'key: "token"' in rendered

    def test_rate_limit_max_in_flight_and_models_env(self, helm_available: None) -> None:
        rendered = _helm_template(
            "--set",
            "rateLimit.enabled=true",
            "--set",
            "rateLimit.maxInFlight=8",
            "--set-json",
            'rateLimit.models={"llama3-70b":{"rpm":10,"tpm":20000,"max_in_flight":2}}',
        )
        assert re.search(r"name: DAARI_RATE_LIMIT__MAX_IN_FLIGHT\s+value: \"8\"", rendered)
        assert "DAARI_RATE_LIMIT__MODELS" in rendered
        assert "llama3-70b" in rendered
        assert "max_in_flight" in rendered
        values = _load_yaml(VALUES)
        assert values["rateLimit"].get("maxInFlight", 0) == 0
        assert values["rateLimit"].get("models", {}) == {}

    def test_integrations_mcp_servers_env_render(self, helm_available: None) -> None:
        """Helm values.integrations.mcpServers → DAARI_INTEGRATIONS__MCP_SERVERS (#1659)."""
        values = _load_yaml(VALUES)
        assert values.get("integrations", {}).get("mcpServers") == []
        rendered_default = _helm_template()
        assert "DAARI_INTEGRATIONS__MCP_SERVERS" not in rendered_default

        rendered = _helm_template(
            "--set-json",
            'integrations.mcpServers=[{"id":"tools","url":"http://mcp:8080/mcp","rpm":60,"tpm":100000}]',
        )
        assert "DAARI_INTEGRATIONS__MCP_SERVERS" in rendered
        assert "tools" in rendered
        assert "http://mcp:8080/mcp" in rendered
        assert "100000" in rendered
        notes = NOTES.read_text(encoding="utf-8")
        assert "integrations.mcpServers" in notes

    def test_rate_limit_reuses_cache_redis_without_duplicate_url(
        self, helm_available: None
    ) -> None:
        rendered = _helm_template(
            "--set",
            "redis.enabled=true",
            "--set",
            "redis.url=redis://shared:6379/0",
            "--set",
            "rateLimit.enabled=true",
            "--set",
            "rateLimit.rpm=60",
            "--set",
            "rateLimit.redisUrl=redis://should-not-appear:6379/9",
        )
        assert rendered.count("DAARI_CACHE__REDIS_URL") == 1
        assert "redis://shared:6379/0" in rendered
        assert "redis://should-not-appear" not in rendered

    def test_notes_document_auth_rate_frontier(self, helm_available: None) -> None:
        text = NOTES.read_text(encoding="utf-8")
        assert "server.apiKeySecret" in text or "DAARI_SERVER__API_KEY" in text
        assert "rateLimit" in text
        assert "frontier" in text
        notes = _helm_notes(
            "--set",
            "server.apiKeySecret.name=daari-master",
            "--set",
            "rateLimit.enabled=true",
            "--set",
            "rateLimit.rpm=10",
            "--set",
            "frontier.enabled=true",
            "--set",
            "frontier.apiKeySecret.name=daari-frontier",
        )
        assert "Master API key" in notes
        assert "Rate limits enabled" in notes
        assert "per-pod SQLite" in notes
        assert "Frontier enabled" in notes
        assert "DAARI_FRONTIER_API_KEY" in notes


class TestHelmTls:
    def test_defaults_omit_tls(self, helm_available: None) -> None:
        rendered = _helm_template()
        assert "DAARI_SERVER__TLS__CERT_FILE" not in rendered
        assert "DAARI_SERVER__TLS__KEY_FILE" not in rendered
        values = _load_yaml(VALUES)
        assert values["tls"]["enabled"] is False
        assert values["tls"]["existingSecret"] == ""

    def test_tls_existing_secret_mounts_env(self, helm_available: None) -> None:
        rendered = _helm_template(
            "--set",
            "tls.enabled=true",
            "--set",
            "tls.existingSecret=daari-tls",
        )
        assert "DAARI_SERVER__TLS__CERT_FILE" in rendered
        assert "DAARI_SERVER__TLS__KEY_FILE" in rendered
        assert 'secretName: "daari-tls"' in rendered or "secretName: daari-tls" in rendered
        assert "/etc/daari/tls" in rendered
        assert "scheme: HTTPS" in rendered

    def test_tls_client_ca_sets_env(self, helm_available: None) -> None:
        rendered = _helm_template(
            "--set",
            "tls.enabled=true",
            "--set",
            "tls.existingSecret=daari-tls",
            "--set",
            "tls.clientCAFile=/etc/daari/tls/ca.crt",
        )
        assert re.search(
            r"name: DAARI_SERVER__TLS__CLIENT_CA\s+value: \"/etc/daari/tls/ca.crt\"",
            rendered,
        )


class TestHelmCors:
    def test_defaults_omit_cors_env(self, helm_available: None) -> None:
        rendered = _helm_template()
        assert "DAARI_SERVER__CORS_ORIGINS" not in rendered
        assert "DAARI_SERVER__SECURITY_HEADERS" not in rendered
        values = _load_yaml(VALUES)
        assert values["server"]["corsOrigins"] == []
        assert values["server"]["securityHeaders"]["enabled"] is True

    def test_cors_origins_json_env(self, helm_available: None) -> None:
        rendered = _helm_template(
            "--set-json",
            'server.corsOrigins=["http://127.0.0.1:11437"]',
        )
        assert "DAARI_SERVER__CORS_ORIGINS" in rendered
        assert "http://127.0.0.1:11437" in rendered

    def test_security_headers_disabled_env(self, helm_available: None) -> None:
        rendered = _helm_template(
            "--set",
            "server.securityHeaders.enabled=false",
        )
        assert re.search(
            r'name: DAARI_SERVER__SECURITY_HEADERS\s+value: "false"',
            rendered,
        )


class TestHelmHeaderPolicy:
    def test_defaults_omit_header_policy_env(self, helm_available: None) -> None:
        rendered = _helm_template()
        assert "DAARI_SERVER__HEADER_POLICY__ENABLED" not in rendered
        assert "DAARI_SERVER__HEADER_POLICY__REQUIRED" not in rendered
        assert "DAARI_SERVER__HEADER_POLICY__DENY" not in rendered
        assert "DAARI_SERVER__HEADER_POLICY__ALLOW" not in rendered
        values = _load_yaml(VALUES)
        hp = values["server"]["headerPolicy"]
        assert hp["enabled"] is False
        assert hp["required"] == []
        assert hp["deny"] == []
        assert hp["allow"] == {}

    def test_header_policy_env_when_enabled(self, helm_available: None) -> None:
        rendered = _helm_template(
            "--set",
            "server.headerPolicy.enabled=true",
            "--set-json",
            'server.headerPolicy.required=["X-Client-Id"]',
            "--set-json",
            'server.headerPolicy.deny=[{"header":"user-agent","exact":"BadBot/1.0"}]',
            "--set-json",
            'server.headerPolicy.allow={"x-daari-env":["prod","staging"]}',
        )
        assert re.search(
            r'name: DAARI_SERVER__HEADER_POLICY__ENABLED\s+value: "true"',
            rendered,
        )
        assert "DAARI_SERVER__HEADER_POLICY__REQUIRED" in rendered
        assert "X-Client-Id" in rendered
        assert "DAARI_SERVER__HEADER_POLICY__DENY" in rendered
        assert "BadBot/1.0" in rendered
        assert "DAARI_SERVER__HEADER_POLICY__ALLOW" in rendered
        assert "x-daari-env" in rendered


def _docs_by_kind(rendered: str) -> dict[str, list[dict]]:
    """Split helm template output into documents keyed by kind."""
    out: dict[str, list[dict]] = {}
    for doc in yaml.safe_load_all(rendered):
        if not doc or not isinstance(doc, dict):
            continue
        kind = doc.get("kind")
        if not kind:
            continue
        out.setdefault(kind, []).append(doc)
    return out


class TestHelmNetworkPolicy:
    def test_networkpolicy_absent_by_default(self, helm_available: None) -> None:
        rendered = _helm_template()
        assert "kind: NetworkPolicy" not in rendered
        values = _load_yaml(VALUES)
        assert values["networkPolicy"]["enabled"] is False

    def test_networkpolicy_renders_when_enabled(self, helm_available: None) -> None:
        rendered = _helm_template(
            "--set",
            "networkPolicy.enabled=true",
            "--set-json",
            'networkPolicy.ingress.from=[{"namespaceSelector":{"matchLabels":{"kubernetes.io/metadata.name":"ingress-nginx"}}}]',
        )
        docs = _docs_by_kind(rendered)
        assert "NetworkPolicy" in docs
        np = docs["NetworkPolicy"][0]
        assert np["apiVersion"] == "networking.k8s.io/v1"
        assert np["spec"]["podSelector"]["matchLabels"]["app.kubernetes.io/name"] == "daari"
        assert "Ingress" in np["spec"]["policyTypes"]
        assert "Egress" in np["spec"]["policyTypes"]
        ingress_from = np["spec"]["ingress"][0]["from"]
        assert any(
            peer.get("namespaceSelector", {})
            .get("matchLabels", {})
            .get("kubernetes.io/metadata.name")
            == "ingress-nginx"
            for peer in ingress_from
        )
        # DNS egress (UDP/TCP 53) always when enabled
        egress_ports = [
            (p.get("protocol"), p.get("port"))
            for rule in np["spec"]["egress"]
            for p in rule.get("ports") or []
        ]
        assert ("UDP", 53) in egress_ports
        assert ("TCP", 53) in egress_ports

    def test_networkpolicy_egress_redis_postgres_frontier(self, helm_available: None) -> None:
        rendered = _helm_template(
            "--set",
            "networkPolicy.enabled=true",
            "--set",
            "redis.enabled=true",
            "--set",
            "postgres.enabled=true",
            "--set",
            "postgres.url=postgresql://daari:daari@postgres:5432/daari",
            "--set",
            "frontier.enabled=true",
        )
        np = _docs_by_kind(rendered)["NetworkPolicy"][0]
        egress_ports = {
            (p.get("protocol"), p.get("port"))
            for rule in np["spec"]["egress"]
            for p in rule.get("ports") or []
        }
        assert ("TCP", 6379) in egress_ports
        assert ("TCP", 5432) in egress_ports
        assert ("TCP", 443) in egress_ports

    def test_networkpolicy_egress_local_backends_when_ollama_set(
        self, helm_available: None
    ) -> None:
        rendered = _helm_template(
            "--set",
            "networkPolicy.enabled=true",
            "--set",
            "ollama.baseUrl=http://ollama:11434",
        )
        np = _docs_by_kind(rendered)["NetworkPolicy"][0]
        egress_ports = {
            (p.get("protocol"), p.get("port"))
            for rule in np["spec"]["egress"]
            for p in rule.get("ports") or []
        }
        assert ("TCP", 11434) in egress_ports

    def test_networkpolicy_prometheus_ingress_when_servicemonitor(
        self, helm_available: None
    ) -> None:
        rendered = _helm_template(
            "--set",
            "networkPolicy.enabled=true",
            "--set",
            "serviceMonitor.enabled=true",
        )
        np = _docs_by_kind(rendered)["NetworkPolicy"][0]
        peers = [peer for rule in np["spec"]["ingress"] for peer in rule.get("from") or []]
        assert any(
            peer.get("namespaceSelector", {})
            .get("matchLabels", {})
            .get("kubernetes.io/metadata.name")
            == "monitoring"
            for peer in peers
        )

    def test_networkpolicy_extra_rules(self, helm_available: None) -> None:
        rendered = _helm_template(
            "--set",
            "networkPolicy.enabled=true",
            "--set-json",
            'networkPolicy.ingress.extra=[{"from":[{"ipBlock":{"cidr":"10.0.0.0/8"}}],"ports":[{"protocol":"TCP","port":11435}]}]',
            "--set-json",
            'networkPolicy.egress.extra=[{"to":[{"ipBlock":{"cidr":"10.1.0.0/16"}}],"ports":[{"protocol":"TCP","port":9000}]}]',
        )
        np = _docs_by_kind(rendered)["NetworkPolicy"][0]
        ingress_cidrs = [
            peer.get("ipBlock", {}).get("cidr")
            for rule in np["spec"]["ingress"]
            for peer in rule.get("from") or []
        ]
        assert "10.0.0.0/8" in ingress_cidrs
        egress_cidrs = [
            peer.get("ipBlock", {}).get("cidr")
            for rule in np["spec"]["egress"]
            for peer in rule.get("to") or []
        ]
        assert "10.1.0.0/16" in egress_cidrs

    def test_networkpolicy_egress_external_redis_url(self, helm_available: None) -> None:
        """Managed Redis via rateLimit.redisUrl (bundled redis.enabled=false) (#1613)."""
        rendered = _helm_template(
            "--set",
            "networkPolicy.enabled=true",
            "--set",
            "redis.enabled=false",
            "--set",
            "rateLimit.enabled=true",
            "--set",
            "rateLimit.redisUrl=redis://managed-redis.example:6379/0",
        )
        np = _docs_by_kind(rendered)["NetworkPolicy"][0]
        egress_ports = {
            (p.get("protocol"), p.get("port"))
            for rule in np["spec"]["egress"]
            for p in rule.get("ports") or []
        }
        assert ("TCP", 6379) in egress_ports

    def test_networkpolicy_egress_external_postgres_url(self, helm_available: None) -> None:
        rendered = _helm_template(
            "--set",
            "networkPolicy.enabled=true",
            "--set",
            "postgres.enabled=false",
            "--set",
            "postgres.url=postgresql://daari:daari@managed-pg.example:5432/daari",
        )
        np = _docs_by_kind(rendered)["NetworkPolicy"][0]
        egress_ports = {
            (p.get("protocol"), p.get("port"))
            for rule in np["spec"]["egress"]
            for p in rule.get("ports") or []
        }
        assert ("TCP", 5432) in egress_ports

    def test_networkpolicy_extra_egress_top_level(self, helm_available: None) -> None:
        rendered = _helm_template(
            "--set",
            "networkPolicy.enabled=true",
            "--set-json",
            'networkPolicy.extraEgress=[{"to":[{"ipBlock":{"cidr":"10.9.0.0/16"}}],"ports":[{"protocol":"TCP","port":5432}]}]',
        )
        np = _docs_by_kind(rendered)["NetworkPolicy"][0]
        egress_cidrs = [
            peer.get("ipBlock", {}).get("cidr")
            for rule in np["spec"]["egress"]
            for peer in rule.get("to") or []
        ]
        assert "10.9.0.0/16" in egress_cidrs


class TestHelmSchedulingSpread:
    def test_affinity_and_spread_absent_by_default(self, helm_available: None) -> None:
        rendered = _helm_template()
        dep = _docs_by_kind(rendered)["Deployment"][0]
        pod_spec = dep["spec"]["template"]["spec"]
        assert "affinity" not in pod_spec
        assert "topologySpreadConstraints" not in pod_spec
        values = _load_yaml(VALUES)
        assert values.get("affinity") in (None, {})
        assert values.get("topologySpreadConstraints") in (None, [])

    def test_affinity_and_topology_spread_passthrough(self, helm_available: None) -> None:
        rendered = _helm_template(
            "--set-json",
            'affinity={"podAntiAffinity":{"preferredDuringSchedulingIgnoredDuringExecution":[{"weight":100,"podAffinityTerm":{"labelSelector":{"matchLabels":{"app.kubernetes.io/name":"daari"}},"topologyKey":"kubernetes.io/hostname"}}]}}',
            "--set-json",
            'topologySpreadConstraints=[{"maxSkew":1,"topologyKey":"topology.kubernetes.io/zone","whenUnsatisfiable":"ScheduleAnyway","labelSelector":{"matchLabels":{"app.kubernetes.io/name":"daari"}}}]',
        )
        dep = _docs_by_kind(rendered)["Deployment"][0]
        pod_spec = dep["spec"]["template"]["spec"]
        assert "podAntiAffinity" in pod_spec["affinity"]
        spreads = pod_spec["topologySpreadConstraints"]
        assert len(spreads) == 1
        assert spreads[0]["topologyKey"] == "topology.kubernetes.io/zone"
        assert spreads[0]["maxSkew"] == 1

    def test_scheduling_knobs_absent_by_default(self, helm_available: None) -> None:
        rendered = _helm_template()
        dep = _docs_by_kind(rendered)["Deployment"][0]
        pod_spec = dep["spec"]["template"]["spec"]
        assert "priorityClassName" not in pod_spec
        assert "nodeSelector" not in pod_spec
        assert "tolerations" not in pod_spec
        assert "initContainers" not in pod_spec
        env_names = {e.get("name") for e in pod_spec["containers"][0].get("env") or []}
        assert "FROM_SECRET" not in env_names
        values = _load_yaml(VALUES)
        assert values.get("priorityClassName") in (None, "")
        assert values.get("nodeSelector") in (None, {})
        assert values.get("tolerations") in (None, [])
        assert values.get("initContainers") in (None, [])
        assert values.get("extraEnv") in (None, [])

    def test_scheduling_knobs_and_extra_env_passthrough(self, helm_available: None) -> None:
        rendered = _helm_template(
            "--set",
            "priorityClassName=gpu-high",
            "--set-json",
            'nodeSelector={"nvidia.com/gpu":"true"}',
            "--set-json",
            'tolerations=[{"key":"nvidia.com/gpu","operator":"Exists","effect":"NoSchedule"}]',
            "--set-json",
            'initContainers=[{"name":"wait","image":"busybox:1.36","command":["sh","-c","true"]}]',
            "--set-json",
            'extraEnv=[{"name":"FROM_SECRET","valueFrom":{"secretKeyRef":{"name":"daari-extra","key":"token"}}}]',
        )
        dep = _docs_by_kind(rendered)["Deployment"][0]
        pod_spec = dep["spec"]["template"]["spec"]
        assert pod_spec["priorityClassName"] == "gpu-high"
        assert pod_spec["nodeSelector"] == {"nvidia.com/gpu": "true"}
        assert pod_spec["tolerations"][0]["key"] == "nvidia.com/gpu"
        assert pod_spec["initContainers"][0]["name"] == "wait"
        env = {e["name"]: e for e in pod_spec["containers"][0]["env"]}
        assert env["FROM_SECRET"]["valueFrom"]["secretKeyRef"]["name"] == "daari-extra"
