"""Shared test doubles and raw Kubernetes JSON fixtures."""

from __future__ import annotations

SAMPLE_KUBECONFIG_YAML = """apiVersion: v1
kind: Config
current-context: prod
clusters:
  - name: prod-cluster
    cluster:
      server: https://prod.example:6443
  - name: staging-cluster
    cluster:
      server: https://staging.example:6443
contexts:
  - name: prod
    context:
      cluster: prod-cluster
      user: prod-user
      namespace: payments
  - name: staging
    context:
      cluster: staging-cluster
      user: staging-user
      namespace: default
users:
  - name: prod-user
    user:
      token: tok-prod
  - name: staging-user
    user:
      token: tok-staging
"""
