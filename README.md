# kuno

A terminal UI for Kubernetes, focused on the parts of cluster work that happen most often: finding a resource, tailing its logs, reading a manifest or describe output, checking events. Everything is keyboard-driven and fast.

## Requirements

- [uv](https://github.com/astral-sh/uv)
- A valid kubeconfig (exec credential plugins, client certificates, bearer tokens, and proxies are supported)

## Install

```sh
uv tool install kuno
```

If you don't have uv:

```sh
curl -LsSf https://astral.sh/uv/install.sh | sh
uv tool install kuno
```

> kuno requires Python 3.11+ and uses `match`/`case` syntax. If your system
> Python is older, `uv tool install` automatically downloads a compatible interpreter.

Then run:

```sh
kuno
```

To update:

```sh
uv tool upgrade kuno
```

## Install from source

```sh
git clone https://github.com/1cadumagalhaes/kuno
cd kuno
uv sync
uv run python -m kuno
```

## Usage

```
kuno [-c CONTEXT] [-n NAMESPACE] [-A] [--readonly] [--kubeconfig PATH] [--view VIEW] [-d]
```

| flag | description |
|---|---|
| `-c`, `--ctx`, `--context` | Kubernetes context to use (overrides config default) |
| `-n`, `--ns`, `--namespace` | Namespace to use (overrides config default) |
| `-A`, `--all-namespaces` | List namespaced resources across all namespaces |
| `--readonly`, `--read-only` | Start in read-only mode (shows `[RO]` and disables mutations) |
| `--kubeconfig` | Path to kubeconfig file (overrides `KUBECONFIG` and default `~/.kube/config`) |
| `--view` | Initial view: any view command or `[aliases]` entry (`pods`, `nodes`, `deploy`, `overview`, …) |
| `-d`, `--debug` | Write debug output to `/tmp/kuno_debug.log` |
| `-v`, `--version` | Print the kuno version |

### Navigation

`j` / `k` or arrow keys move through the resource list. `g` / `G` jump to top and bottom.

Press `:` to open the command bar, or `ctrl+p` for the Textual system command palette.

### Key Bindings (main explorer)

| Key | Action |
|---|---|
| `j` / `k` or arrows | Navigate list |
| `g` / `G` | Jump top / bottom |
| `Enter` | Drill into selected resource (workloads, services, nodes, cronjobs and ingresses drill into related resources) |
| `d` | **Describe** selected resource |
| `i` | Toggle **Info** side panel |
| `y` | View **YAML** manifest (clean by default; `m` toggles `managedFields`) |
| `x` | **Decode** selected Secret or view ConfigMap data |
| `/` | Live table **filter** (`text`, `!exclude`, `-l key=val`) |
| `0` | Toggle **all namespaces** view |
| `f` | **Pin/unpin** the selected context or namespace (works in `[RO]`) |
| `r` | **Refresh** current view |
| `L` or `l` | Open **Logs** for selected resource |
| `ctrl+l` | Open **workload logs** from the selected pod |
| `C` | Jump to **Contexts** view |
| `N` | Jump to **Namespaces** view |
| `P` | Jump to **Pods** view |
| `h` | Show / hide **hidden namespaces** |
| `ctrl+d` | **Delete** selected resource (with confirmation), or **stop** active tunnel in `:pf` |
| `ctrl+r` | **Restart** selected deployment/statefulset/daemonset (with confirmation) |
| `t` | **Trigger** selected CronJob as a manual Job (with confirmation) |
| `s` | Open **Shell** in selected pod/container (blocked in `[RO]`), or **suspend / resume** selected CronJob |
| `F` | **Port-forward** selected pod or service (allowed in `[RO]`) |
| `ctrl+x` | **Clear failed** pods in current namespace (with confirmation) |
| `ctrl+e` | View **Events** for the selection, live-watched (`w` keeps warnings only) |
| `ctrl+o` | **Sort** cycle |
| `Backspace` | Go back |
| `?` | Show all keybindings |
| `:` | Open command bar |
| `ctrl+p` | Textual system command palette |

### `:` Commands

| command | description |
|---|---|
| `:pods` / `:containers` | switch to pods / containers |
| `:deploy` / `:deployments` | switch to deployments view |
| `:sts` / `:statefulsets` | switch to statefulsets view |
| `:svc` / `:services` | switch to services view |
| `:pvc` | switch to PVC view |
| `:secrets` | switch to secrets view |
| `:configmaps` / `:cm` | switch to configmaps view |
| `:jobs` / `:job` | switch to jobs view |
| `:cronjobs` / `:cj` / `:cronjob` | switch to cronjobs view |
| `:daemonsets` / `:ds` / `:daemonset` | switch to daemonsets view |
| `:replicasets` / `:rs` / `:replicaset` | switch to replicasets view |
| `:nodes` / `:no` / `:node` | switch to nodes view |
| `:ingresses` / `:ing` / `:ingress` | switch to ingresses view |
| `:hpa` / `:horizontalpodautoscalers` | switch to horizontal pod autoscalers view |
| `:pv` / `:persistentvolumes` | switch to persistent volumes view |
| `:storageclasses` / `:sc` / `:storageclass` | switch to storage classes view |
| `:endpoints` / `:ep` / `:endpointslices` | switch to endpoint slices view |
| `:pdb` / `:poddisruptionbudgets` | switch to pod disruption budgets view |
| `:netpol` / `:networkpolicies` | switch to network policies view |
| `:serviceaccounts` / `:sa` | switch to service accounts view |
| `:roles` / `:role` | switch to roles view |
| `:clusterroles` / `:clusterrole` | switch to cluster roles view |
| `:rolebindings` / `:rb` / `:rolebinding` | switch to role bindings view |
| `:clusterrolebindings` / `:crb` / `:clusterrolebinding` | switch to cluster role bindings view |
| `:crds` / `:crd` | list cluster CRDs (opens installed extra view or generic printer-column view) |
| `:contexts` | switch to contexts view |
| `:namespaces` / `:ns [name\|all]` / `:namespace [name\|all]` | switch namespace, or list across all namespaces |
| `:ctx <name>` | switch context |
| `:logs` | open logs for selected resource |
| `:shell` / `:exec` | open an interactive shell in the selected pod or container |
| `:pf` / `:portforward` / `:portforwards` | list active port-forwards |
| `:yaml` | view raw manifest |
| `:describe` | describe output with inline events |
| `:events` | view events; live-watched, with `w` toggling warnings only |
| `:del` / `:delete` | delete selected resource (with confirmation) |
| `:restart` | rollout restart selected resource (with confirmation) |
| `:overview` / `:pulse` | cluster and namespace health overview (`p` pods, `n` nodes, `e` warnings) |
| `:trigger` | trigger a job from the selected cronjob (with confirmation) |
| `:suspend` | suspend or resume the selected cronjob (with confirmation) |
| `:clear-failed` / `:clear-succeeded` / `:clear-evicted` | delete all pods in a terminal state for the current namespace (with confirmation) |
| `:info` / `:hide-info` | toggle the info side panel |
| `:config` | open the config screen |
| `:theme [name]` | set theme, or reset to the system theme when unnamed |
| `:about` / `:version` | show the about panel / print the version |
| `:keys` | toggle the key hints footer |
| `:back` / `:refresh` | go back / refresh the current view |
| `:help` | show this command list |
| `:quit` / `:q` | quit kuno |

### Logs Screen

| Key | Action |
|---|---|
| `y` / `ctrl+c` | Copy rendered output / raw output |
| `d` | Open log detail panel |
| `f` | Toggle follow mode |
| `j` / `k` | Previous / next line |
| `page up` / `page down` | Previous / next page |
| `g` / `G` (or `home` / `end`) | Jump to top / bottom |
| `h` / `l` (or left / right) | Scroll horizontally |
| `/` | Focus filter input |
| `s` | Focus since (time) input |
| `t` | Toggle timestamps |
| `w` | Toggle line wrapping |
| `m` | Cycle display mode (raw / structured) |
| `p` | Toggle **previous** container logs |
| `r` | Reload logs |
| `ctrl+u` | Clear filter |
| `[` / `]` | Previous / next pod (workload views) |
| `a` | Show all replicas (workload views) |
| `ctrl+h` / `ctrl+l` | Previous / next container |

### Manifest / Describe Screens

`/` toggles search and `n` / `N` cycle matches. `[` and `]` jump between YAML keys at any nesting level. `j` / `k` / `h` / `l` scroll and `g` / `G` jump to top or bottom. In the YAML view, `y` copies the manifest, `m` toggles `managedFields`, and `r` reloads it.

### Events and Overview

`ctrl+e` (or `:events`) opens the events of the selected resource and keeps them **live**: a watch stream adds new events as they land. With nothing to select — or from a view without events — it shows the whole namespace (or the whole cluster in all-namespaces mode). `w` keeps warnings only, `/` filters, and `d` shows the detail panel.

`:overview` (alias `:pulse`, or `--view overview`) opens a read-only dashboard: node readiness with CPU/memory utilization, pod counts by state, and the recent warnings table. `p`, `n` and `e` jump straight to pods, nodes and the warnings-only events list.

### Utilization columns

The Pods view shows CPU and memory against the **limit** when one is set, with a `%` of that limit: `900m/1 90%`. When no limit is set it falls back to usage against the request, without a percentage. The Nodes and Overview views show usage against **capacity**, always with a percentage: `900m/1 90%`, `2Gi/8Gi 25%`. Cells are tinted `yellow` from 70% and bold red from 85%, so pressure is visible without reading the numbers. Columns sort by utilization, then by absolute usage.

## CRD Extras

Core kuno ships with `:crds` for browsing any CRD using its printer columns. Install optional first-class extra packages for richer views, tinting, drill-downs, and resource actions:

```sh
uv tool install "kuno[argocd]"
uv tool install "kuno[argo-workflows]"
uv tool install "kuno[argo]"   # bundle: argocd, argo-workflows, argo-rollouts
uv tool install "kuno[all]"    # all 10 official extras
```

| extra | CRDs | commands / aliases |
|---|---|---|
| `argocd` | `Application`, `ApplicationSet`, `AppProject` | `:applications` (`:apps`, `:app`), `:applicationsets` (`:appsets`, `:appset`), `:appprojects` (`:appproj`) |
| `argo-workflows` | `Workflow`, `CronWorkflow`, `WorkflowTemplate` | `:workflows` (`:wf`), `:cronworkflows` (`:cwf`), `:workflowtemplates` (`:wftmpl`) |
| `argo-rollouts` | `Rollout`, `AnalysisRun` | `:rollouts` (`:ro`), `:analysisruns` (`:ar`) |
| `traefik` | `IngressRoute`, `IngressRouteTCP`, `Middleware`, `TLSStore` | `:ingressroutes` (`:ir`, `:ingressroute`), `:ingressroutetcps` (`:irtcp`), `:middlewares` (`:mw`, `:middleware`), `:tlsstores` (`:tlsstore`) |
| `cert-manager` | `Certificate`, `CertificateRequest`, `Issuer`, `ClusterIssuer`, `Challenge` | `:certificates` (`:cert`, `:certs`), `:certificaterequests` (`:cr`), `:issuers` (`:issuer`), `:clusterissuers` (`:cissuer`), `:challenges` (`:challenge`) |
| `external-secrets` | `ExternalSecret`, `SecretStore`, `ClusterSecretStore` | `:externalsecrets` (`:es`, `:extsecret`), `:secretstores` (`:ss`), `:clustersecretstores` (`:css`) |
| `gateway-api` | `Gateway`, `HTTPRoute`, `GRPCRoute`, `ReferenceGrant` | `:gateways` (`:gtw`, `:gw`), `:httproutes` (`:httproute`), `:grpcroutes` (`:grpcroute`), `:referencegrants` (`:refgrant`) |
| `prometheus` | `ServiceMonitor`, `PodMonitor`, `PrometheusRule`, `Alertmanager` | `:servicemonitors` (`:sm`, `:smon`), `:podmonitors` (`:pm`, `:pmon`), `:prometheusrules` (`:promrule`, `:prules`), `:alertmanagers` (`:am`) |
| `keda` | `ScaledObject`, `ScaledJob`, `TriggerAuthentication` | `:scaledobjects` (`:so`, `:keda`), `:scaledjobs` (`:sj`), `:triggerauthentications` (`:ta`) |
| `helm` | Helm v3 `Secret` releases | `:helm` (`:releases`, `:hr`), `:helm-revisions` (`:hrev`) |
| `argo` | bundle | installs `argocd`, `argo-workflows`, `argo-rollouts` |
| `all` | bundle | installs all 10 official extras |

Third-party extras implement `register(registry)` using the public `kuno.ext` SDK and expose it under `[project.entry-points."kuno.extras"]`. When installed in the same environment, kuno discovers them automatically on startup.

## Configuration

kuno reads from `~/.config/kuno/config.toml` on startup and writes back when you save from `:config`.

```toml
[ui]
theme = "system"

[logs]
wrap = false
timestamps = false
mode = "raw"        # raw or structured
tail_lines = 500

[defaults]
# context = "my-context"
# namespace = "default"

[namespaces]
hidden = ["kube-system", "kube-public"]

[namespaces.context_overrides."my-context"]
hidden = ["default"]

[safety]
read_only = false

[contexts."my-context"]
read_only = true

[aliases]
cap = "nodes"
prod = "ctx production"

[favorites]
contexts = ["production"]
namespaces = ["payments", "observability"]
```

`[aliases]` maps a short name onto any command, and those aliases complete in the command bar, appear in `:help` and work with `--view`. `[favorites]` is written by `f` in the Contexts and Namespaces views: pinned rows are marked `★`, sorted first, and stay local — pinning works even in read-only mode.

`theme` accepts `system`, which derives the palette from the terminal itself, or any [Textual built-in theme](https://textual.textualize.io/guide/design/#themes) name. Inside the app, `:theme` with no name resets to `system`.

`[namespaces] hidden` takes glob patterns for namespaces to leave out of the Namespaces view and the namespace picker; `h` in the Namespaces view shows them again for the session. `[namespaces.context_overrides."<context>"]` sets the list for one context, overriding the global one.

`[safety] read_only = true` starts every context in read-only mode, while `[contexts."<context>"] read_only = true|false` overrides it per context. Passing `--readonly` on the CLI always forces read-only mode.

kuno remembers the last namespace you used per context (stored in `~/.cache/kuno/state.json`), so switching back to a context restores the namespace you had selected.

## Development

```sh
uv sync
make test
make check   # format + lint + typecheck + changelog + tests
make run     # run against current kubeconfig
make dev-tools  # install pinned tu (terminal-use) for real-terminal UI checks
make tui-check  # run kuno under tu against a local fake Kubernetes API
make tui-test   # run real-terminal pytest suite under tu
```

`uv run python scripts/check_tui_terminal.py --png shot.png` saves a real-terminal PNG capture (add `--theme nord` to exercise a named theme).

To target a specific context or namespace during development:

```sh
make run CTX=my-context NS=my-namespace
```
