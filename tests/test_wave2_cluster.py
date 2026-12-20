"""Tests for Wave 2 cluster, networking, storage, and RBAC parsers."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from kuno.k8s.cluster_parsers import (
    cluster_detail_fields,
    parse_clusterrole,
    parse_clusterrolebinding,
    parse_endpointslice,
    parse_hpa,
    parse_ingress,
    parse_netpol,
    parse_node,
    parse_node_metrics,
    parse_pdb,
    parse_pv,
    parse_role,
    parse_rolebinding,
    parse_serviceaccount,
    parse_storageclass,
)
from kuno.models import (
    ClusterRoleBindingRow,
    ClusterRoleRow,
    EndpointSliceRow,
    HpaRow,
    IngressRow,
    NetPolRow,
    NodeRow,
    PdbRow,
    PvRow,
    RoleBindingRow,
    RoleRow,
    ServiceAccountRow,
    StorageClassRow,
)

_NOW = datetime(2026, 1, 1, 0, 0, 0, tzinfo=UTC)
_CREATED = "2025-12-31T23:55:00Z"


def test_parse_node_metrics_extracts_usage_and_skips_malformed():
    payload = {
        "items": [
            {"metadata": {"name": "node-a"}, "usage": {"cpu": "250m", "memory": "1Gi"}},
            {"metadata": {"name": "node-b"}, "usage": {"cpu": "1", "memory": "2Gi"}},
            {"metadata": {}, "usage": {"cpu": "1", "memory": "1Gi"}},
            {"metadata": {"name": "bad-usage"}, "usage": "oops"},
            {"metadata": {"name": "bad-shape"}, "usage": {"cpu": "100m"}},
            "not-an-object",
        ]
    }
    assert parse_node_metrics(payload) == {
        "node-a": {"cpu": "250m", "memory": "1Gi"},
        "node-b": {"cpu": "1", "memory": "2Gi"},
    }
    assert parse_node_metrics({"items": "bad"}) == {}


def test_parse_node_ready_roles_taints_and_metrics():
    raw = {
        "metadata": {
            "name": "node-1",
            "creationTimestamp": _CREATED,
            "labels": {
                "node-role.kubernetes.io/control-plane": "",
                "node-role.kubernetes.io/worker": "",
                "node-role.kubernetes.io/": "",
                "kubernetes.io/role": "infra",
            },
        },
        "spec": {
            "taints": [
                {"key": "dedicated", "value": "gpu", "effect": "NoSchedule"},
                {"key": "node.kubernetes.io/unreachable", "effect": "NoExecute"},
                {"value": "missing-key", "effect": "NoSchedule"},
            ]
        },
        "status": {
            "conditions": [
                {"type": "MemoryPressure", "status": "False"},
                {"type": "Ready", "status": "True"},
            ],
            "allocatable": {"cpu": "4", "memory": "8Gi"},
            "capacity": {"cpu": "8", "memory": "16Gi"},
            "addresses": [
                {"type": "ExternalIP", "address": "203.0.113.1"},
                {"type": "InternalIP", "address": "10.0.0.1"},
            ],
            "nodeInfo": {
                "kubeletVersion": "v1.30.1",
                "osImage": "Ubuntu 24.04",
                "containerRuntimeVersion": "containerd://1.7.20",
            },
        },
    }
    row = parse_node(raw, _NOW, metrics={"cpu": "500m", "memory": "2Gi"})
    assert row is not None
    assert row.status == "Ready"
    assert row.unschedulable is False
    assert row.roles == "control-plane,infra,worker"
    assert row.taints == (
        "dedicated=gpu:NoSchedule",
        "node.kubernetes.io/unreachable:NoExecute",
    )
    assert row.taints_count == 2
    assert row.cpu_cap_m == 4000
    assert row.mem_cap_b == 8 * 1024**3
    assert row.cpu_use_m == 500
    assert row.mem_use_b == 2 * 1024**3
    assert row.internal_ip == "10.0.0.1"
    assert row.kubelet_version == "v1.30.1"
    assert row.os_image == "Ubuntu 24.04"
    assert row.runtime == "containerd://1.7.20"
    assert row.age_seconds == 300
    assert row.kind == "node"


def test_parse_node_not_ready_unschedulable_capacity_fallback_and_no_metrics():
    raw = {
        "metadata": {"name": "node-2"},
        "spec": {"unschedulable": True},
        "status": {
            "conditions": [{"type": "Ready", "status": "False"}],
            "capacity": {"cpu": "2", "memory": "4Gi"},
        },
    }
    row = parse_node(raw, _NOW)
    assert row is not None
    assert row.status == "NotReady,SchedulingDisabled"
    assert row.unschedulable is True
    assert row.roles == "-"
    assert row.taints == ()
    assert row.taints_count == 0
    assert row.cpu_cap_m == 2000
    assert row.mem_cap_b == 4 * 1024**3
    assert row.cpu_use_m is None
    assert row.mem_use_b is None
    assert row.internal_ip == "-"
    assert row.kubelet_version == "-"
    assert row.age_seconds is None


def test_parse_node_unknown_status_when_ready_condition_missing_or_not_boolean():
    unknown = parse_node(
        {
            "metadata": {"name": "a"},
            "status": {"conditions": [{"type": "Ready", "status": "Unknown"}]},
        },
        _NOW,
    )
    assert unknown is not None
    assert unknown.status == "Unknown"
    missing = parse_node({"metadata": {"name": "b"}, "status": "malformed"}, _NOW)
    assert missing is not None
    assert missing.status == "Unknown"


def test_parse_ingress_v1_tls_addresses_and_backends():
    raw = {
        "metadata": {"name": "web", "namespace": "prod", "creationTimestamp": _CREATED},
        "spec": {
            "ingressClassName": "nginx",
            "tls": [{"hosts": ["example.com"], "secretName": "tls"}],
            "rules": [
                {
                    "host": "example.com",
                    "http": {
                        "paths": [
                            {"path": "/", "backend": {"service": {"name": "web"}}},
                            {"path": "/api", "backend": {"service": {"name": "api"}}},
                            {"path": "/dup", "backend": {"service": {"name": "web"}}},
                        ]
                    },
                },
                {"host": "example.com"},
                {
                    "host": "www.example.com",
                    "http": {"paths": [{"backend": {"serviceName": "legacy"}}]},
                },
            ],
            "defaultBackend": {"service": {"name": "fallback"}},
        },
        "status": {
            "loadBalancer": {
                "ingress": [
                    {"ip": "203.0.113.10"},
                    {"hostname": "lb.example.com"},
                    {"ip": "203.0.113.10"},
                    {"hostname": "lb2.example.com", "ip": "203.0.113.11"},
                ]
            }
        },
    }
    row = parse_ingress(raw, _NOW)
    assert row is not None
    assert row.ingress_class == "nginx"
    assert row.hosts == "example.com,www.example.com"
    assert row.address == "203.0.113.10,lb.example.com,203.0.113.11"
    assert row.ports == "80, 443"
    assert row.backends == ("web", "api", "legacy", "fallback")
    assert row.namespace == "prod"
    assert row.age_seconds == 300
    assert row.kind == "ingress"


def test_parse_ingress_annotation_legacy_host_star_and_defaults():
    raw = {
        "metadata": {
            "name": "legacy",
            "annotations": {"kubernetes.io/ingress.class": "traefik"},
        },
        "spec": {
            "rules": [{}, {"host": "a.test"}],
            "backend": {"serviceName": "old-default"},
        },
    }
    row = parse_ingress(raw, _NOW)
    assert row is not None
    assert row.ingress_class == "traefik"
    assert row.hosts == "*,a.test"
    assert row.address == "-"
    assert row.ports == "80"
    assert row.backends == ("old-default",)


def test_parse_ingress_handles_malformed_sections():
    row = parse_ingress(
        {"metadata": {"name": "x"}, "spec": [], "status": "bad"},
        _NOW,
    )
    assert row is not None
    assert row.ingress_class == "-"
    assert row.hosts == "-"
    assert row.address == "-"
    assert row.backends == ()


def test_parse_hpa_resource_utilization_with_current_metrics():
    raw = {
        "metadata": {"name": "web-hpa", "namespace": "prod", "creationTimestamp": _CREATED},
        "spec": {
            "scaleTargetRef": {"kind": "Deployment", "name": "web"},
            "minReplicas": 2,
            "maxReplicas": 10,
            "metrics": [
                {
                    "type": "Resource",
                    "resource": {
                        "name": "cpu",
                        "target": {"type": "Utilization", "averageUtilization": 80},
                    },
                }
            ],
        },
        "status": {
            "currentReplicas": 3,
            "desiredReplicas": 5,
            "currentMetrics": [
                {
                    "type": "Resource",
                    "resource": {
                        "name": "cpu",
                        "current": {"averageUtilization": 45},
                    },
                }
            ],
        },
    }
    row = parse_hpa(raw, _NOW)
    assert row is not None
    assert row.target == "Deployment/web"
    assert row.min_replicas == 2
    assert row.max_replicas == 10
    assert row.current_replicas == 3
    assert row.desired_replicas == 5
    assert row.targets == "cpu 45%/80%"
    assert row.namespace == "prod"
    assert row.age_seconds == 300
    assert row.kind == "hpa"


def test_parse_hpa_average_value_and_external_pods_object_targets():
    raw = {
        "metadata": {"name": "mixed"},
        "spec": {
            "maxReplicas": 4,
            "metrics": [
                {
                    "type": "Resource",
                    "resource": {
                        "name": "memory",
                        "target": {"averageValue": "512Mi"},
                    },
                },
                {
                    "type": "Pods",
                    "pods": {
                        "metric": {"name": "http_requests"},
                        "target": {"averageValue": "10"},
                    },
                },
                {
                    "type": "External",
                    "external": {
                        "metric": {"name": "queue"},
                        "target": {"averageValue": "100"},
                    },
                },
                {
                    "type": "Object",
                    "object": {
                        "metric": {"name": "rps"},
                        "target": {"value": "1k"},
                    },
                },
            ],
        },
        "status": {
            "currentMetrics": [
                {
                    "type": "Resource",
                    "resource": {
                        "name": "memory",
                        "current": {"averageValue": "200Mi"},
                    },
                },
                {
                    "type": "Pods",
                    "pods": {
                        "metric": {"name": "http_requests"},
                        "current": {"averageValue": "4"},
                    },
                },
                {
                    "type": "External",
                    "external": {
                        "metric": {"name": "queue"},
                        "current": {"averageValue": "20"},
                    },
                },
                {
                    "type": "Object",
                    "object": {
                        "metric": {"name": "rps"},
                        "current": {"value": "500"},
                    },
                },
            ]
        },
    }
    row = parse_hpa(raw, _NOW)
    assert row is not None
    assert row.min_replicas is None
    assert row.target == "-"
    assert row.max_replicas == 4
    assert row.current_replicas == 0
    assert row.targets == "memory 200Mi/512Mi,http_requests 4/10,queue 20/100,rps 500/1k"


def test_parse_hpa_missing_current_metric_shows_unknown():
    raw = {
        "metadata": {"name": "h"},
        "spec": {
            "minReplicas": True,
            "maxReplicas": "8",
            "metrics": [
                {
                    "type": "Resource",
                    "resource": {
                        "name": "cpu",
                        "target": {"averageUtilization": 70},
                    },
                }
            ],
        },
        "status": {"currentReplicas": True, "desiredReplicas": 2},
    }
    row = parse_hpa(raw, _NOW)
    assert row is not None
    assert row.min_replicas is None
    assert row.max_replicas == 0
    assert row.current_replicas == 0
    assert row.desired_replicas == 2
    assert row.targets == "cpu <unknown>/70%"


def test_parse_hpa_skips_malformed_metrics():
    raw = {
        "metadata": {"name": "h"},
        "spec": {"metrics": ["bad", {"type": "Resource", "resource": {}}]},
    }
    row = parse_hpa(raw, _NOW)
    assert row is not None
    assert row.targets == "-"


def test_parse_pv_access_modes_claim_and_details():
    raw = {
        "metadata": {"name": "pv-1", "creationTimestamp": _CREATED},
        "spec": {
            "capacity": {"storage": "50Gi"},
            "accessModes": [
                "ReadWriteOnce",
                "ReadOnlyMany",
                "ReadWriteMany",
                "ReadWriteOncePod",
                "CustomMode",
            ],
            "persistentVolumeReclaimPolicy": "Retain",
            "claimRef": {"namespace": "prod", "name": "data"},
            "storageClassName": "fast",
        },
        "status": {"phase": "Bound", "reason": "Synced"},
    }
    row = parse_pv(raw, _NOW)
    assert row is not None
    assert row.capacity == "50Gi"
    assert row.access == "RWO,ROX,RWX,RWOP,CustomMode"
    assert row.reclaim_policy == "Retain"
    assert row.status == "Bound"
    assert row.claim == "prod/data"
    assert row.storage_class == "fast"
    assert row.reason == "Synced"
    assert row.age_seconds == 300
    assert row.kind == "pv"


def test_parse_pv_defaults_and_claim_without_namespace():
    row = parse_pv(
        {"metadata": {"name": "pv-2"}, "spec": {"claimRef": {"name": "solo"}}},
        _NOW,
    )
    assert row is not None
    assert row.capacity == "-"
    assert row.access == "-"
    assert row.reclaim_policy == "-"
    assert row.status == "Unknown"
    assert row.claim == "solo"
    assert row.storage_class == "-"
    assert row.reason == "-"


@pytest.mark.parametrize(
    ("annotations", "expected"),
    [
        ({"storageclass.kubernetes.io/is-default-class": "true"}, True),
        ({"storageclass.beta.kubernetes.io/is-default-class": "true"}, True),
        ({"storageclass.kubernetes.io/is-default-class": "false"}, False),
        ({}, False),
    ],
)
def test_parse_storageclass_default_annotation(annotations, expected):
    raw = {
        "metadata": {
            "name": "gp3",
            "annotations": annotations,
            "creationTimestamp": _CREATED,
        },
        "provisioner": "ebs.csi.aws.com",
        "reclaimPolicy": "Delete",
        "volumeBindingMode": "WaitForFirstConsumer",
        "allowVolumeExpansion": True,
    }
    row = parse_storageclass(raw, _NOW)
    assert row is not None
    assert row.provisioner == "ebs.csi.aws.com"
    assert row.reclaim_policy == "Delete"
    assert row.volume_binding_mode == "WaitForFirstConsumer"
    assert row.allow_expansion is True
    assert row.is_default is expected
    assert row.age_seconds == 300
    assert row.kind == "storageclass"


def test_parse_storageclass_defaults_and_false_expansion():
    row = parse_storageclass(
        {"metadata": {"name": "sc"}, "allowVolumeExpansion": "true"},
        _NOW,
    )
    assert row is not None
    assert row.provisioner == "-"
    assert row.reclaim_policy == "-"
    assert row.volume_binding_mode == "-"
    assert row.allow_expansion is False
    assert row.is_default is False


def test_parse_endpointslice_counts_ports_endpoints_and_service_label():
    raw = {
        "metadata": {
            "name": "web-abc",
            "namespace": "prod",
            "creationTimestamp": _CREATED,
            "labels": {"kubernetes.io/service-name": "web"},
        },
        "addressType": "IPv4",
        "ports": [
            {"port": 80, "protocol": "TCP"},
            {"port": 443},
            {"port": "bad", "protocol": "TCP"},
        ],
        "endpoints": [
            {"addresses": ["10.0.0.1", "10.0.0.2"], "conditions": {"ready": True}},
            {"addresses": ["10.0.0.3", "10.0.0.1"], "conditions": {"ready": False}},
            {"addresses": ["10.0.0.4"]},
            {"addresses": ["10.0.0.5"], "conditions": {}},
        ],
    }
    row = parse_endpointslice(raw, _NOW)
    assert row is not None
    assert row.address_type == "IPv4"
    assert row.ready_count == 3
    assert row.total_count == 4
    assert row.ports == "80/TCP,443/TCP"
    assert row.endpoints == "10.0.0.1,10.0.0.2,10.0.0.3 (+2)"
    assert row.service_name == "web"
    assert row.namespace == "prod"
    assert row.age_seconds == 300
    assert row.kind == "endpointslice"


def test_parse_endpointslice_defaults_and_three_or_fewer_addresses():
    raw = {
        "metadata": {"name": "s"},
        "endpoints": [
            {"addresses": ["10.0.0.1"]},
            {"addresses": ["10.0.0.2"]},
            {"addresses": ["10.0.0.3"]},
        ],
    }
    row = parse_endpointslice(raw, _NOW)
    assert row is not None
    assert row.address_type == "-"
    assert row.ports == "-"
    assert row.endpoints == "10.0.0.1,10.0.0.2,10.0.0.3"
    assert row.service_name == "-"
    assert row.ready_count == 3
    empty = parse_endpointslice(
        {"metadata": {"name": "e"}, "endpoints": "bad"},
        _NOW,
    )
    assert empty is not None
    assert empty.endpoints == "-"
    assert empty.total_count == 0


def test_parse_pdb_int_and_percentage_values():
    raw = {
        "metadata": {"name": "api-pdb", "namespace": "prod", "creationTimestamp": _CREATED},
        "spec": {
            "minAvailable": "50%",
            "selector": {"matchLabels": {"tier": "web", "app": "api"}},
        },
        "status": {
            "disruptionsAllowed": 1,
            "currentHealthy": 3,
            "desiredHealthy": 2,
        },
    }
    row = parse_pdb(raw, _NOW)
    assert row is not None
    assert row.min_available == "50%"
    assert row.max_unavailable == "-"
    assert row.allowed_disruptions == 1
    assert row.current_healthy == 3
    assert row.desired_healthy == 2
    assert row.selector == "app=api,tier=web"
    assert row.namespace == "prod"
    assert row.age_seconds == 300
    assert row.kind == "pdb"


def test_parse_pdb_integer_values_and_malformed_bools():
    row = parse_pdb(
        {
            "metadata": {"name": "pdb"},
            "spec": {"minAvailable": 2, "maxUnavailable": 0},
        },
        _NOW,
    )
    assert row is not None
    assert row.min_available == "2"
    assert row.max_unavailable == "0"
    assert row.selector == "-"
    bad = parse_pdb(
        {
            "metadata": {"name": "pdb"},
            "spec": {"minAvailable": True, "maxUnavailable": False},
        },
        _NOW,
    )
    assert bad is not None
    assert bad.min_available == "-"
    assert bad.max_unavailable == "-"


def test_parse_netpol_empty_and_explicit_pod_selector():
    empty = parse_netpol(
        {
            "metadata": {"name": "all", "namespace": "prod", "creationTimestamp": _CREATED},
            "spec": {"podSelector": {}},
        },
        _NOW,
    )
    assert empty is not None
    assert empty.pod_selector == "<all>"
    assert empty.policy_types == "Ingress"
    assert empty.ingress_rules == 0
    assert empty.egress_rules == 0
    assert empty.namespace == "prod"
    assert empty.age_seconds == 300
    assert empty.kind == "netpol"

    explicit = parse_netpol(
        {
            "metadata": {"name": "web"},
            "spec": {
                "podSelector": {"matchLabels": {"tier": "web", "app": "shop"}},
                "policyTypes": ["Ingress", "Egress"],
                "ingress": [{"from": []}, {"from": []}],
                "egress": [{"to": []}],
            },
        },
        _NOW,
    )
    assert explicit is not None
    assert explicit.pod_selector == "app=shop,tier=web"
    assert explicit.policy_types == "Ingress,Egress"
    assert explicit.ingress_rules == 2
    assert explicit.egress_rules == 1


def test_parse_netpol_inferred_policy_types_and_missing_selector():
    ingress_only = parse_netpol(
        {"metadata": {"name": "i"}, "spec": {"podSelector": {}, "ingress": [{}]}},
        _NOW,
    )
    assert ingress_only is not None
    assert ingress_only.policy_types == "Ingress"
    egress_only = parse_netpol(
        {"metadata": {"name": "e"}, "spec": {"podSelector": {}, "egress": [{}]}},
        _NOW,
    )
    assert egress_only is not None
    assert egress_only.policy_types == "Egress"
    both = parse_netpol(
        {
            "metadata": {"name": "b"},
            "spec": {"podSelector": {}, "ingress": [{}], "egress": [{}]},
        },
        _NOW,
    )
    assert both is not None
    assert both.policy_types == "Ingress,Egress"
    missing = parse_netpol({"metadata": {"name": "m"}, "spec": {}}, _NOW)
    assert missing is not None
    assert missing.pod_selector == "-"
    assert missing.policy_types == "Ingress"


@pytest.mark.parametrize(
    ("raw_flag", "expected"),
    [(True, "yes"), (False, "no"), (None, "-"), ("true", "-"), (1, "-")],
)
def test_parse_serviceaccount_automount_and_secrets(raw_flag, expected):
    raw: dict[str, object] = {
        "metadata": {"name": "default", "namespace": "prod", "creationTimestamp": _CREATED},
        "secrets": [{"name": "a"}, {"name": "b"}],
    }
    if raw_flag is not None:
        raw["automountServiceAccountToken"] = raw_flag
    row = parse_serviceaccount(raw, _NOW)
    assert row is not None
    assert row.secrets_count == 2
    assert row.automount == expected
    assert row.namespace == "prod"
    assert row.age_seconds == 300
    assert row.kind == "serviceaccount"


def test_parse_serviceaccount_missing_secrets():
    row = parse_serviceaccount(
        {"metadata": {"name": "sa"}, "secrets": "bad"},
        _NOW,
    )
    assert row is not None
    assert row.secrets_count == 0
    assert row.automount == "-"


def test_parse_role_rules_summary_and_namespace():
    raw = {
        "metadata": {"name": "reader", "namespace": "prod", "creationTimestamp": _CREATED},
        "rules": [
            {"resources": ["pods", "services"], "verbs": ["get", "list"]},
            {"nonResourceURLs": ["/healthz", "/metrics"], "verbs": ["get"]},
            {"resources": [], "verbs": ["watch"]},
        ],
    }
    row = parse_role(raw, _NOW)
    assert row is not None
    assert row.rules_count == 3
    assert row.rules_summary == (
        "pods,services [get,list]",
        "/healthz,/metrics [get]",
        "- [watch]",
    )
    assert row.namespace == "prod"
    assert row.age_seconds == 300
    assert row.kind == "role"


def test_parse_clusterrole_aggregated_and_summary_limit():
    rules = [{"resources": [f"res{i}"], "verbs": ["get"]} for i in range(12)]
    plain = parse_clusterrole(
        {"metadata": {"name": "plain"}, "rules": rules[:2]},
        _NOW,
    )
    assert plain is not None
    assert plain.aggregated is False
    assert plain.rules_count == 2
    assert plain.rules_summary == ("res0 [get]", "res1 [get]")

    aggregated = parse_clusterrole(
        {
            "metadata": {"name": "agg", "creationTimestamp": _CREATED},
            "aggregationRule": {
                "clusterRoleSelectors": [{"matchLabels": {"rbac.example.com/aggregate": "true"}}]
            },
            "rules": rules,
        },
        _NOW,
    )
    assert aggregated is not None
    assert aggregated.aggregated is True
    assert aggregated.rules_count == 12
    assert len(aggregated.rules_summary) == 10
    assert aggregated.rules_summary[0] == "res0 [get]"
    assert aggregated.rules_summary[-1] == "res9 [get]"
    assert aggregated.age_seconds == 300
    assert aggregated.kind == "clusterrole"

    empty = parse_clusterrole(
        {"metadata": {"name": "empty"}, "aggregationRule": {}, "rules": []},
        _NOW,
    )
    assert empty is not None
    assert empty.aggregated is False
    assert empty.rules_summary == ()


def test_parse_rolebinding_subjects_zero_one_and_three():
    base_meta = {"name": "binding", "namespace": "prod", "creationTimestamp": _CREATED}
    role_ref = {"kind": "Role", "name": "reader"}
    empty = parse_rolebinding(
        {"metadata": base_meta, "roleRef": role_ref, "subjects": []},
        _NOW,
    )
    assert empty is not None
    assert empty.role_ref == "Role/reader"
    assert empty.subjects == "-"
    assert empty.subjects_detail == ()
    assert empty.namespace == "prod"
    assert empty.age_seconds == 300
    assert empty.kind == "rolebinding"

    single = parse_rolebinding(
        {
            "metadata": base_meta,
            "roleRef": role_ref,
            "subjects": [{"kind": "User", "name": "alice"}],
        },
        _NOW,
    )
    assert single is not None
    assert single.subjects == "User/alice"
    assert single.subjects_detail == ("User/alice",)

    many = parse_rolebinding(
        {
            "metadata": base_meta,
            "roleRef": role_ref,
            "subjects": [
                {"kind": "ServiceAccount", "namespace": "prod", "name": "app"},
                {"kind": "User", "name": "bob"},
                {"kind": "Group", "name": "devs"},
                {"kind": "User"},
            ],
        },
        _NOW,
    )
    assert many is not None
    assert many.subjects == "ServiceAccount/prod/app (+2)"
    assert many.subjects_detail == (
        "ServiceAccount/prod/app",
        "User/bob",
        "Group/devs",
    )


def test_parse_clusterrolebinding_role_ref_and_subjects():
    raw = {
        "metadata": {"name": "cluster-binding", "creationTimestamp": _CREATED},
        "roleRef": {"kind": "ClusterRole", "name": "admin"},
        "subjects": [
            {"kind": "Group", "name": "system:masters"},
            {"kind": "User", "name": "root"},
        ],
    }
    row = parse_clusterrolebinding(raw, _NOW)
    assert row is not None
    assert row.role_ref == "ClusterRole/admin"
    assert row.subjects == "Group/system:masters (+1)"
    assert row.subjects_detail == ("Group/system:masters", "User/root")
    assert row.age_seconds == 300
    assert row.kind == "clusterrolebinding"
    missing_ref = parse_clusterrolebinding(
        {"metadata": {"name": "x"}, "roleRef": {"kind": "ClusterRole"}},
        _NOW,
    )
    assert missing_ref is not None
    assert missing_ref.role_ref == "-"


def test_cluster_detail_fields_covers_all_thirteen_row_types():
    node = NodeRow(
        name="n1",
        status="Ready",
        roles="control-plane",
        taints_count=2,
        taints=("a=b:NoSchedule", "c:NoExecute"),
        kubelet_version="v1.30.1",
        age_seconds=300,
        cpu_use_m=500,
        cpu_cap_m=4000,
        mem_use_b=2 * 1024**3,
        mem_cap_b=8 * 1024**3,
        internal_ip="10.0.0.1",
        os_image="Ubuntu",
        runtime="containerd://1.7",
    )
    assert dict(cluster_detail_fields(node)) == {
        "status": "Ready",
        "roles": "control-plane",
        "taints": "a=b:NoSchedule, c:NoExecute",
        "kubelet": "v1.30.1",
        "os": "Ubuntu",
        "runtime": "containerd://1.7",
        "internal ip": "10.0.0.1",
        "cpu": "use 500m / cap 4",
        "memory": "use 2Gi / cap 8Gi",
        "age": "5m",
    }

    ingress = IngressRow(
        name="web",
        ingress_class="nginx",
        hosts="a.test",
        address="203.0.113.1",
        ports="80, 443",
        age_seconds=300,
        backends=("web", "api"),
        namespace="prod",
    )
    assert dict(cluster_detail_fields(ingress)) == {
        "class": "nginx",
        "hosts": "a.test",
        "address": "203.0.113.1",
        "ports": "80, 443",
        "backends": "web, api",
        "age": "5m",
    }

    hpa = HpaRow(
        name="h",
        target="Deployment/web",
        min_replicas=None,
        max_replicas=10,
        current_replicas=2,
        desired_replicas=4,
        targets="cpu 45%/80%",
        age_seconds=300,
    )
    assert dict(cluster_detail_fields(hpa)) == {
        "target": "Deployment/web",
        "min replicas": "-",
        "max replicas": "10",
        "current replicas": "2",
        "desired replicas": "4",
        "targets": "cpu 45%/80%",
        "age": "5m",
    }

    pv = PvRow(
        name="pv",
        capacity="50Gi",
        access="RWO",
        reclaim_policy="Retain",
        status="Bound",
        claim="prod/data",
        storage_class="fast",
        age_seconds=300,
        reason="Synced",
    )
    assert dict(cluster_detail_fields(pv)) == {
        "capacity": "50Gi",
        "access": "RWO",
        "reclaim policy": "Retain",
        "status": "Bound",
        "claim": "prod/data",
        "storage class": "fast",
        "reason": "Synced",
        "age": "5m",
    }

    storageclass = StorageClassRow(
        name="gp3",
        provisioner="ebs.csi.aws.com",
        reclaim_policy="Delete",
        volume_binding_mode="WaitForFirstConsumer",
        allow_expansion=True,
        is_default=True,
        age_seconds=300,
    )
    assert dict(cluster_detail_fields(storageclass)) == {
        "provisioner": "ebs.csi.aws.com",
        "reclaim policy": "Delete",
        "volume binding mode": "WaitForFirstConsumer",
        "allow expansion": "yes",
        "default": "yes",
        "age": "5m",
    }

    endpointslice = EndpointSliceRow(
        name="web-abc",
        address_type="IPv4",
        ready_count=2,
        total_count=3,
        ports="80/TCP",
        endpoints="10.0.0.1,10.0.0.2 (+2)",
        age_seconds=300,
        service_name="web",
        namespace="prod",
    )
    assert dict(cluster_detail_fields(endpointslice)) == {
        "address type": "IPv4",
        "ready": "2/3",
        "ports": "80/TCP",
        "endpoints": "10.0.0.1,10.0.0.2 (+2)",
        "service": "web",
        "age": "5m",
    }

    pdb = PdbRow(
        name="api-pdb",
        min_available="50%",
        max_unavailable="-",
        allowed_disruptions=1,
        current_healthy=3,
        desired_healthy=2,
        age_seconds=300,
        selector="app=api",
        namespace="prod",
    )
    assert dict(cluster_detail_fields(pdb)) == {
        "min available": "50%",
        "max unavailable": "-",
        "allowed disruptions": "1",
        "current healthy": "3",
        "desired healthy": "2",
        "selector": "app=api",
        "age": "5m",
    }

    netpol = NetPolRow(
        name="default-deny",
        pod_selector="<all>",
        policy_types="Ingress,Egress",
        ingress_rules=0,
        egress_rules=2,
        age_seconds=300,
        namespace="prod",
    )
    assert dict(cluster_detail_fields(netpol)) == {
        "pod selector": "<all>",
        "policy types": "Ingress,Egress",
        "ingress rules": "0",
        "egress rules": "2",
        "age": "5m",
    }

    serviceaccount = ServiceAccountRow(
        name="default",
        secrets_count=2,
        age_seconds=300,
        automount="yes",
        namespace="prod",
    )
    assert dict(cluster_detail_fields(serviceaccount)) == {
        "secrets": "2",
        "automount": "yes",
        "age": "5m",
    }

    role = RoleRow(
        name="reader",
        rules_count=2,
        age_seconds=300,
        rules_summary=("pods [get,list]", "/healthz [get]"),
        namespace="prod",
    )
    assert dict(cluster_detail_fields(role)) == {
        "rules": "2",
        "rules summary": "pods [get,list]; /healthz [get]",
        "age": "5m",
    }

    clusterrole = ClusterRoleRow(
        name="admin",
        rules_count=1,
        aggregated=True,
        age_seconds=300,
        rules_summary=("pods [get]",),
    )
    assert dict(cluster_detail_fields(clusterrole)) == {
        "aggregated": "yes",
        "rules": "1",
        "rules summary": "pods [get]",
        "age": "5m",
    }

    rolebinding = RoleBindingRow(
        name="binding",
        role_ref="Role/reader",
        subjects="User/alice (+1)",
        subjects_detail=("User/alice", "Group/devs"),
        age_seconds=300,
        namespace="prod",
    )
    assert dict(cluster_detail_fields(rolebinding)) == {
        "role ref": "Role/reader",
        "subjects": "User/alice, Group/devs",
        "age": "5m",
    }

    clusterrolebinding = ClusterRoleBindingRow(
        name="cluster-binding",
        role_ref="ClusterRole/admin",
        subjects="User/root",
        subjects_detail=("User/root",),
        age_seconds=300,
    )
    assert dict(cluster_detail_fields(clusterrolebinding)) == {
        "role ref": "ClusterRole/admin",
        "subjects": "User/root",
        "age": "5m",
    }


_PARSERS = [
    parse_node,
    parse_ingress,
    parse_hpa,
    parse_pv,
    parse_storageclass,
    parse_endpointslice,
    parse_pdb,
    parse_netpol,
    parse_serviceaccount,
    parse_role,
    parse_clusterrole,
    parse_rolebinding,
    parse_clusterrolebinding,
]


@pytest.mark.parametrize("parser", _PARSERS)
def test_parsers_return_none_without_metadata_name(parser):
    assert parser({"metadata": {"namespace": "prod"}}, _NOW) is None
    assert parser({}, _NOW) is None


@pytest.mark.parametrize("parser", _PARSERS)
def test_parsers_tolerate_malformed_sections(parser):
    raw = {
        "metadata": {
            "name": "broken",
            "labels": "bad",
            "annotations": "bad",
            "creationTimestamp": "not-a-date",
        },
        "spec": "bad",
        "status": ["bad"],
        "rules": "bad",
        "subjects": "bad",
        "endpoints": "bad",
        "secrets": "bad",
        "ports": "bad",
        "roleRef": "bad",
    }
    row = parser(raw, _NOW)
    assert row is not None
    assert row.name == "broken"
    assert row.age_seconds is None
