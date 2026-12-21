# Proxmox_samohosting_edition_iso_v2

**Proxmox Selfhosting Edition ISO v2** — project description
Document version: 1.1 (draft) · Project version: 2.0 · Status: proposed

---

## 1. Summary

A bootable USB image that turns a bare x86-64 machine into a finished home server in one sitting.

Booting the stick installs Proxmox VE unattended. On first boot the machine reads the **Community Helper Scripts** catalog, normalizes it into a grouped menu, and offers a recommended preset ("Selfhosting Starter Lab") next to the full browsable catalog. Before anything is created, the selection is checked against the host's real CPU, RAM and disk. Then, without further input, the installer creates the required LXC containers and VMs, installs the chosen software into them, and provisions a separate dashboard container with every service already linked. The user ends up with a Proxmox host, a set of isolated workloads, and a working start page: a home server, not a pile of manual steps.

The project name is the canonical identifier and matches the repository directory exactly: `Proxmox_samohosting_edition_iso_v2`.

> Not affiliated with Proxmox Server Solutions GmbH. "Proxmox" is used descriptively to identify the upstream platform this project automates.

---

## 2. Problem

Standing up a self-hosted stack today means: installing a hypervisor, reading dozens of community guides, creating containers one by one, guessing at RAM/disk/network settings, fixing port collisions, and then hand-editing a dashboard so the links are not scattered across browser bookmarks. A competent user loses an evening; everyone else gives up.

The individual pieces already exist and are mature: Proxmox VE and its unattended installer, the Community Helper Scripts project (`community-scripts/ProxmoxVE`) with several hundred container and VM installers, Homepage/Homarr for the start page. What is missing is the **integration layer**: something that reads that catalog, turns it into a browsable, grouped menu with a sensible recommended starting point, checks whether the selected software actually fits the machine, and then deploys it end to end. This project does not compete with Community Helper Scripts — it consumes it.

## 3. Goals

| # | Goal | Measure |
|---|------|---------|
| G1 | Zero-touch Proxmox installation from USB | No keyboard input after boot menu |
| G2 | Live catalog, no hand-maintained app list | Catalog discovered from a pinned Community Helper Scripts revision, refreshable at runtime |
| G3 | Automatic grouping | Every discovered app lands in exactly one visible category; unknown apps go to "Other", never disappear |
| G4 | Guided selection | One recommended preset plus the full catalog, à la carte and manual |
| G5 | Honest resource fit | CPU, RAM and disk checked per app and in aggregate; oversized plans blocked before creation |
| G6 | Automated deployment | Containers and VMs created, apps installed, links verified |
| G7 | Pre-wired dashboard | Every installed service appears with correct URL/icon |
| G8 | Predictable, idempotent runs | Re-running repairs instead of duplicating |
| G9 | Honest failure | One broken app does not abort the batch; state is resumable |
| G10 | Reproducible builds | Pinned upstream revisions, checksummed artifacts, CI-tested |

## 4. Non-goals

- Replacing Proxmox clustering, HA, Ceph, or enterprise features.
- A Kubernetes/container-orchestration platform. Containers first, VMs where the upstream script only offers a VM.
- A fork or mirror of Community Helper Scripts. We consume upstream installers and metadata; we do not maintain a parallel app collection.
- Long-term app administration (backups, upgrades, monitoring) — v2 ships a `status`/`repair`/`update` command surface, but full fleet management is roadmap, not scope.
- Supporting arbitrary/unknown hardware or 32-bit systems.
- Being a general-purpose Linux distro or a desktop environment.

## 5. Target users

1. **Home user / beginner** — wants "NAS + media + photos + ad-blocking" without reading docs. Picks the recommended preset, sees that it fits the machine, accepts defaults.
2. **Homelab enthusiast** — browses the full live catalog, filters by category, checks the resource math before committing, edits the plan if needed.
3. **Small office / club** — needs a documented, reproducible baseline on one box (files, wiki, monitoring, backup target) whose resource footprint is validated up front.

## 6. User journey

**Stage 1 — Flash and boot.** User writes the ISO to an 8 GB+ stick (`dd`, balenaEtcher, Ventoy-compatible layout), boots the target machine, selects the USB device in the firmware boot menu. Nothing else.

**Stage 2 — Unattended install (~5–10 min).** Proxmox VE installs from an embedded answer file: hostname, timezone, storage layout, network (DHCP with reservation, or static), root access via SSH key and/or a generated password. Progress is visible on the console but requires no interaction.

**Stage 3 — First boot and menu (< 1 min).** The host boots, and the provisioning service starts. The console prints:

```
==========================================================
  Proxmox Selfhosting Edition — setup is ready
  Open:  http://192.168.1.10:8000
  Catalog: Community Helper Scripts @ a1b2c3d — 241 apps
==========================================================
```

The same wizard is reachable over the LAN from a phone or laptop, and a minimal TUI fallback runs on the physical console for machines with no usable network.

**Stage 4 — Choose.** The wizard opens on a **recommended preset** — *Selfhosting Starter Lab*, a curated set sized for a typical 8–16 GB box — and offers three paths that all lead to the same review screen:
- **Use the recommended preset** — one click straight to review; the preset is a starting point, not a lock, so apps can still be added or removed.
- **Build your own** — browse the live catalog discovered from Community Helper Scripts, grouped automatically into categories (Media, Files & Backup, Photos, Home Automation, Network & DNS, Development, Monitoring, Security, Productivity, Other). Search, filter by category and workload type (LXC/VM), see each app's resource cost.
- **Manual** — edit the generated plan directly (YAML/JSON) for full control.

The catalog is read at startup: from the Community Helper Scripts revision pinned into the ISO, refreshed from upstream when the network allows. The active commit and app count are always visible in the footer, so a stale menu is a fact the user can see.

**Stage 5 — Review and confirm.** A plan preview lists every workload: name, LXC or VM, template, vCPU, RAM, disk, IP, ports, and the resulting URL. Next to it, a **fit panel** compares the selection against the host's actual capacity — physical cores and threads, usable RAM after the hypervisor reserve, free space on the target storage — with a verdict per app (`fits`, `tight`, `does not fit`) and one for the plan as a whole. A blocking problem names the offending app and the cheapest way out ("Jellyfin wants 2 GB, 1.1 GB usable — remove X or add RAM"). Nothing is created until the plan passes, or the user explicitly acknowledges a warning. One click: **Deploy**.

**Stage 6 — Deploy.** Per-app progress with live logs and a retry button per failed item. The dashboard container is provisioned first so links resolve as apps come online.

**Stage 7 — Handover.** A summary screen (and `/root/selfhost-credentials.txt`, mode 0600) lists the dashboard URL, every service URL, generated credentials, and suggested next steps (backups, updates, DNS). The wizard disables itself and, optionally, removes its firewall exception.

## 7. Definition of done

From a cold boot on reference hardware (16 GB RAM, 1 TB SSD, 100 Mbit downlink) to a reachable dashboard with all selected services healthy: **≤ 45 minutes wall clock, zero terminal commands typed by the user.**

Technical acceptance:
- `build.sh` produces a byte-identical ISO from the same `build.toml` and pinned inputs.
- Cold boot reaches a grouped catalog of ≥ 150 upstream apps with the recommended preset resolved and resource-checked, within 2 minutes of first boot on a 100 Mbit link.
- Every upstream app that is unattended-capable appears in exactly one category; unmapped apps are listed explicitly under "Other" and reviewed at every upstream ref bump.
- An oversized selection is rejected before any container or VM is created, with a message naming the apps and the missing resource.
- Re-running deployment on an installed host makes no duplicate containers and converges to the same state.
- A deliberately broken catalog entry fails its own step, is marked `failed`, and leaves all other services healthy.
- Every dashboard link returns HTTP 200 (or the app's documented health endpoint) after deployment.
- Automated end-to-end test passes in QEMU with OVMF, both DHCP and static network modes.

## 8. Architecture

```
┌─────────────────────────────────────────────────────────────────┐
│ Build host (Linux/Docker)                                       │
│  build.toml ──► answer.toml ──► proxmox-auto-install-assistant  │
│                 payload/    ──►        │                        │
│  community-scripts @ pinned ref ──► catalog snapshot            │
│                 presets/    ───────────┴──► selfhost-v2.iso     │
└─────────────────────────────────────────────────────────────────┘
                                    │ dd / Etcher
                                    ▼
┌─────────────────────────────────────────────────────────────────┐
│ Target machine                                                  │
│                                                                 │
│  [1] Proxmox VE unattended install  (answer file, no prompts)   │
│                          │                                      │
│  [2] First boot: selfhost-firstboot.service (oneshot)           │
│        ├── catalog sync: upstream @ pinned ref, or snapshot       │
│        ├── normalize + group + merge overlay and presets          │
│        ├── collect host facts (cores, RAM, storage, virt)         │
│        ├── serve wizard  http://<host>:8000  (+ console TUI)      │
│        └── wait for confirmation                                  │
│                          │                                      │
│  [3] Deployer (idempotent, journaled)                           │
│        ├── resource-fit gate on fresh host facts                │
│        ├── IPAM: allocate addresses, reserve in state           │
│        ├── create LXC (pct) or VM (qm) from pinned upstream     │
│        ├── health-check each service                            │
│        ├── render Homepage config ──► dashboard container       │
│        └── write summary + credentials                          │
│                          │                                      │
│  [4] Result: PVE host + N app workloads + dashboard              │
└─────────────────────────────────────────────────────────────────┘
```

### Components

| Component | Responsibility | Tech |
|---|---|---|
| `iso/` build pipeline | Fetch and verify the PVE ISO, generate the answer file, inject the payload, remaster, sign | Bash + Docker, `proxmox-auto-install-assistant`, `xorriso`, `sha256sum` |
| `wizard/` | Selection UI over the live catalog, fit panel, plan preview, progress, summary; LAN web UI + console TUI | Python 3.12, FastAPI, Jinja2 + HTMX (no JS build step), `dialog` for TUI |
| `engine/` | Plan computation, resource-fit gate, IP allocation, container/VM creation, app install, health checks, journal, dashboard rendering | Python; `pct`, `qm`, `pvesh`, pinned community-scripts |
| `catalog/` | Upstream sync adapter, normalization and grouping rules, overlay, presets, snapshot, JSON Schema | YAML/JSON, JSON Schema, Pydantic |
| `payload/` | Everything embedded in the ISO and executed on first boot | Python wheel + systemd unit + catalog snapshot + presets |

Design rule: the ISO is a **thin carrier**. The catalog adapter, engine and wizard live in one Python package so the same code runs at build time (snapshot creation and validation), in tests, and on the installed host.

## 9. Unattended install

`proxmox-auto-install-assistant` (pinned version) prepares the ISO:

```
prepare-iso proxmox-ve_9.x.iso \
  --fetch-from iso \
  --answer-file answer.toml \
  --on-first-boot payload/install-firstboot.sh
```

- Answer-file keys are validated at build time (`validate-answer`), so schema drift breaks the build, not the customer's install.
- If the pinned assistant version does not support the first-boot hook, the fallback is a small systemd unit shipped inside a post-install payload — the build fails loudly if neither path is available.
- The PVE ISO is always downloaded from the official source and SHA256-verified before use; we add a payload, we do not patch Proxmox itself.

**Build-time configuration (`build.toml`)** — the only file a maintainer must edit to produce a variant:

```toml
[identity]
hostname        = "pve"
domain          = "home.arpa"
timezone        = "Europe/Berlin"
admin_email     = "admin@example.com"

[access]
root_ssh_keys   = ["ssh-ed25519 AAAA... build@ci"]
root_password   = "generate"        # generated, printed once, never baked as a constant

[storage]
filesystem      = "ext4"            # ext4 | xfs | zfs-raid0 | zfs-raid1
disk            = "auto"            # auto = first non-removable disk

[network]
mode            = "dhcp"            # dhcp | static
# cidr = "192.168.1.10/24"; gateway = "192.168.1.1"; dns = ["192.168.1.1"]

[stack]
dashboard       = "homepage"        # homepage | homarr | none
preset          = "starter-lab"     # recommended preset shown first

[catalog]
upstream        = "community-scripts/ProxmoxVE"
ref             = "2026.11.0"       # tag or commit — never a moving branch
refresh         = "on-first-boot"   # off | on-first-boot | always
offline_bundle  = false             # true = also cache templates + installer scripts on the ISO
```

## 10. Wizard

- **Web UI first** (phones are the realistic input device), bound to the LAN interface only, HTTP with a self-signed cert optional; a one-time token printed on the console gates the first session.
- **Console TUI** mirrors the same flow for offline/air-gapped machines and broken networks.
- **State machine**: `idle → selecting → reviewing → deploying → done | failed`. Refresh-safe; the UI re-attaches to a running deployment by reading the journal.
- **Plan preview** is the contract: what the user sees is exactly what the engine executes.
- **Manual mode** exposes the plan as editable YAML with schema validation on save. Advanced users get the same guarantees, not a bypass.

## 11. Selection model

Two doors into the same catalog, plus an escape hatch:

- **Recommended preset** — *Selfhosting Starter Lab* by default, selectable per build with `preset =` in `build.toml`. A preset is a named, versioned list of upstream app IDs with a pitch and a minimum-hardware statement. Choosing it pre-fills the selection; the user can still add or remove apps afterwards.
- **Full catalog** — everything discovered from Community Helper Scripts, grouped automatically, searchable, filterable by category, workload type (`lxc`/`vm`) and resource cost.
- **Manual** — direct plan editing for advanced users, with the same schema validation and the same resource checks.

Presets are curated, but not hard-coded into the engine: they live in `catalog/presets/*.yaml`, are validated against the pinned snapshot at build time, and fail the build if an ID no longer resolves. Suggested preset set for v2: *Selfhosting Starter Lab* (default), *Media Server*, *Smart Home*, *Privacy & Files*, *Developer*, *Monitoring*. The upstream catalog stays authoritative for what exists; presets only express an opinion about what goes well together and what fits which class of hardware.

Dependency handling is explicit: `requires` (must also be installed, e.g. a *arr app needs a download client), `after` (ordering only), `conflicts` (e.g. two DNS servers claiming port 53 on the same address). Some edges come from upstream metadata, the rest from our overlay. The wizard resolves and displays the closure before the user confirms.

## 12. Catalog: discovered from Community Helper Scripts

The catalog is **not** a hand-maintained list in this repository. It is discovered at runtime from the Community Helper Scripts project (`community-scripts/ProxmoxVE`), which already describes several hundred LXC and VM installers, their type, OS/template and resource recommendations. Our job is to read that data reliably, normalize it, group it, enrich what is missing, and pin it.

### 12.1 Sync

- **Pinned ref, three modes.** `refresh = "on-first-boot"` (default): the snapshot shipped in the ISO is authoritative, and the wizard attempts one upstream refresh, keeping the newer revision if it validates and falling back to the snapshot if it does not. `"off"`: snapshot only (air-gapped). `"always"`: refresh on every wizard start.
- **A snapshot always exists.** Metadata for the pinned ref is embedded in the ISO even in online builds, so the menu renders with no network at all. The footer shows the active commit and snapshot age.
- **Manual refresh** on an installed host: `selfhost catalog update [--ref <tag|commit>]`, journaled and reversible.

### 12.2 Normalization pipeline

`discover → parse → normalize → enrich → group → validate → cache`

- **Discovery** reads the upstream layout as of the pinned ref (script paths plus their metadata sidecars). The layout is isolated in one adapter module with contract tests, so an upstream change is a contained fix, not a rewrite.
- **Normalization** produces one internal record per app: stable slug, display name, type (`lxc`/`vm`), upstream script path, OS/template, declared resources, category tags, source links.
- **Enrichment** comes from our **overlay** (`catalog/overlay/*.yaml`), keyed by upstream slug: health-check path, URL pattern, dashboard icon and group, port hints, dependency/conflict edges, hardware caveats (e.g. "needs `/dev/dri` for transcoding"). The overlay **only adds**; it never restates what upstream owns, so upstream changes flow through without merge conflicts.
- **Missing data is explicit.** Upstream entries without resource figures get class-based defaults (light/medium/heavy) and are flagged `estimated`; the UI shows `~` and the review screen says so. A guess is never presented as a spec.
- **Grouping** maps upstream category tags onto a fixed set of top-level groups — Media, Files & Backup, Photos, Home Automation, Network & DNS, Development, Monitoring, Security, Productivity, Other — so the menu looks stable across upstream tag churn. Unmapped apps land in *Other*: visible, never dropped. The mapping table is versioned here.
- **Validation** enforces the JSON Schema and referential integrity (presets, overlay keys, icons) before anything reaches the UI.

### 12.3 Example: normalized record

```json
{
  "id": "jellyfin",
  "name": "Jellyfin",
  "type": "lxc",
  "upstream": "community-scripts/ProxmoxVE@2026.11.0:ct/jellyfin.sh",
  "categories": ["media"],
  "group": "Media",
  "resources": { "cores": 2, "ram_mb": 2048, "disk_gb": 8, "estimated": false },
  "network": { "ports": [8096] },
  "url": "http://{{ip}}:8096",
  "health": { "type": "http", "path": "/health", "expect": 200 },
  "overlay": true
}
```

### 12.4 Presets

```yaml
# catalog/presets/starter-lab.yaml
id: starter-lab
name: "Selfhosting Starter Lab"
pitch: "The default: files, photos, ad-blocking, media and a dashboard, sized for 8–16 GB"
apps:                     # the dashboard is added implicitly, not listed here
  - adguard-home
  - filebrowser
  - immich
  - jellyfin
  - uptime-kuma
min_ram_gb: 8
recommended_ram_gb: 16
min_cores: 4
min_disk_gb: 128
notes: "Immich is the largest consumer; drop it to fit an 8 GB / 128 GB box."
```

Presets are authored ahead of each release, shipped inside the ISO, and validated at build time against the pinned snapshot; an ID that no longer resolves fails CI. They need no network, so the recommended path works on an air-gapped machine. At runtime, if upstream renamed something after a refresh, the preset degrades gracefully: the missing app is shown as "unavailable in this catalog revision" and the rest still deploy — a preset is a starting point, never a lock.

### 12.5 Upstream is the source of truth

We do not vendor installers into the repo — except inside explicit offline bundles, with attribution and checksums — and we do not maintain our own app descriptions. If upstream adds an app today, it appears in tomorrow's catalog refresh without a release from us. Our release cadence controls the *pinned baseline*, not the catalog's contents.

## 13. Resource fit checks

The wizard must answer one question honestly: *does this selection actually fit this machine?* Checks run three times — live while selecting, authoritatively at review, and once more immediately before creation, because facts can change between review and deploy (another VM started, a backup filled the pool).

### 13.1 Host facts

Collected at wizard start and refreshed before deploy: physical cores and threads, total RAM and current usage, ZFS ARC target (if ZFS), free space per storage pool with thin-pool metadata headroom, virtualization support (VT-x/AMD-V), and existing guests (for re-runs on a used host).

### 13.2 Requirement model

Per app: `cores`, `ram_mb`, `disk_gb`, `type`. Values come from upstream metadata when declared; otherwise from a class default marked `estimated: true`. Defaults are deliberately conservative and visible. Presets also carry `min_ram_gb`, `min_cores` and `min_disk_gb`, so the recommended set can be judged before the user even opens it.

### 13.3 Verdicts

| Verdict | Meaning | Behaviour |
|---|---|---|
| `fits` | Plan within comfortable headroom | Deploy allowed |
| `tight` | Above comfort threshold, under hard cap | Deploy allowed after explicit acknowledgement; the UI explains what will be under pressure |
| `does not fit` | Hard cap exceeded | Blocked until the user removes apps or raises capacity |

Default thresholds (configurable in `build.toml`):
- **RAM**: usable = total − hypervisor reserve (1.5 GB) − ZFS ARC. `tight` above 80% of usable, block above 100%.
- **Disk**: `tight` above 85% of free pool space, block above 100%. Thin provisioning makes the cap soft in reality, which is exactly why it must be loud.
- **CPU**: `tight` above 1× threads, block above 2× threads (severe oversubscription). vCPU is a scheduling hint, not a hard partition, and the UI says so explicitly.
- **Per app**: an app whose own requirement exceeds total usable resources is `does not fit` regardless of the aggregate.

### 13.4 Explain, don't nag

Every verdict names the cause and the cheapest fix: "Immich needs 4 GB, 3.2 GB usable — remove Jellyfin (2 GB) or move to 16 GB." The review screen shows a per-app table plus one aggregate bar per resource. The same numbers are journaled at deploy time together with a hash of the host facts, so a post-mortem can tell whether the plan was honest at the moment it ran.

The wizard never silently downsizes an app to make it fit, and never hides a `tight` verdict behind a default. Overrides are explicit, typed, and recorded.

## 14. Deployment engine

**Pipeline per plan:** validate → fit-check → allocate → order → execute in dependency waves → health-check → render dashboard → summarize.

- **Fit gate.** The engine re-reads host facts and recomputes the verdict. A plan that no longer passes is rejected before any guest is created; a `tight` plan requires the acknowledgement token issued at review, and a re-acknowledgement if the numbers moved.
- **IPAM.** Workload addresses are handed out by the network's DHCP server when the guest is created (`ip=dhcp`), then pinned as static inside the guest and in its Proxmox net0 config using the DHCP-granted IPv4/prefix/gateway. The engine uses that address for links, credentials, health checks and the dashboard; if no DHCP address is obtained, the failed CT is removed and the error names DHCP as the cause. DHCP reservations by container MAC are recommended on the router so an expired lease is not handed to another device.
- **Creation.** `pct create` for unprivileged containers, `qm` for VM-based scripts, then the pinned upstream installer executed non-interactively with pre-seeded answers (hostname, timezone, admin user, storage target). No interactive TTY; upstream scripts that cannot run unattended are listed as "manual install" and are not deployable from the wizard.
- **Ordering.** Waves are derived from `after` / `requires`; independent apps in a wave run with bounded parallelism (default 2) to avoid saturating disk and network on small hosts.
- **Journal.** Append-only JSONL at `/var/lib/samohosting_installer/journal.jsonl` plus a state file. Every step is idempotent and keyed by app ID; `selfhost repair` re-runs only what is not `healthy`.
- **Failure policy.** Default: continue with independent apps, mark the failed one, surface the log tail and a retry action. `--fail-fast` available for debugging.
- **Health checks.** HTTP probe or `pct exec` check per app, with a per-app timeout; a container that starts but whose service never answers is reported as `degraded`, not `ok`.

## 15. Dashboard container

A dedicated LXC running **Homepage** (default). Rationale: its configuration is plain YAML, so the engine can generate a complete, correct `services.yaml` from the normalized catalog — groups matching the catalog grouping, names, icons, descriptions, URLs, and widgets/API keys where the app exposes them. Homarr is offered as an alternative for users who prefer a database-driven UI; it is wired the same way but with fewer auto-generated widgets.

The dashboard container is created **first** in the plan so its address is known to every subsequent link, and rendered **last** so only healthy services are listed (failed ones appear in a "Needs attention" group instead of silently vanishing).

Output is deterministic: same plan in, same dashboard out, diffable in git.

## 16. Networking

- Single flat LAN by default (`vmbr0`, bridged). Workloads get their own addresses from the reserved pool.
- Optional **name-based** mode for users who want `jellyfin.home.arpa` instead of `http://192.168.1.212:8096`: one container runs a local DNS resolver (AdGuard Home or Pi-hole) and one runs a reverse proxy (Caddy) with a wildcard certificate from its internal CA. Enabled per-plan, never silently.
- Optional **remote access** is explicitly out of scope for v2 (no tunnels, no port-forward automation). Documentation covers the safe patterns (WireGuard/Tailscale) without automating credential distribution.
- Host firewall: the wizard port is open on the LAN only, and closed by the completion step.

## 17. Security model

| Concern | Decision |
|---|---|
| Default credentials | None. Root access via injected SSH key and/or a generated password shown once on the console and in the 0600 credentials file |
| Containers | Unprivileged by default; `privileged: true` requires an explicit catalog entry and a visible warning in the plan |
| Secrets at rest | Generated per-service admin passwords in the state file, 0600, root-only; dashboard widgets use least-privilege API keys where supported |
| Supply chain | Upstream ISO SHA256-verified; catalog pinned to an upstream commit, snapshot checksummed, refresh fetched over HTTPS and schema-validated before use; every installer pinned to a tag/commit; release ISO checksummed and GPG-signed |
| Attack surface | Wizard bound to LAN, token-gated, single-use, auto-disabled after completion; no telemetry, no phone-home |
| Blast radius | Each app isolated in its own container, no host mounts beyond explicitly declared datasets |

## 18. Offline mode

Every build embeds the **catalog snapshot** — metadata for the pinned upstream ref — so the menu works with no network at all. Default builds are otherwise **online**: the target machine downloads LXC/VM templates and installer scripts during deployment, refreshing metadata from Community Helper Scripts if it can. `offline_bundle = true` additionally embeds the installer scripts and base templates for the pinned ref, growing the ISO by roughly 1.5–3 GB, for air-gapped or unreliable networks. The wizard footer always shows the catalog commit and snapshot age, so a stale menu is a visible fact rather than a mystery.

## 19. Reference hardware and sizing

| Profile | RAM | Cores | Disk | Typical stack |
|---|---|---|---|---|
| Minimum | 8 GB | 4 | 128 GB SSD | Recommended preset minus its largest app, or 2–3 light apps (DNS, files, wiki) |
| Comfortable | 16 GB | 6 | 512 GB SSD | Full recommended preset, media, photos, monitoring |
| Room to grow | 32 GB+ | 8+ | 1 TB NVMe | Full catalog, VMs, ZFS mirror |

Host overhead is real: Proxmox itself plus ZFS ARC reserves 2–8 GB. The wizard computes this "host reserve" line item and the fit checks refuse plans that eat it. The table above is the same model the checks enforce — a preview, not a second source of truth. Two NICs, UEFI, and a wired connection are recommended; Wi-Fi is supported only as a post-install manual step.

## 20. Repository layout

```
.
├── PROJECT_DESCRIPTION.md
├── build.toml
├── iso/
│   ├── Dockerfile
│   ├── build.sh
│   └── answer/answer.toml.tmpl
├── payload/
│   ├── install-firstboot.sh
│   └── selfhost-firstboot.service
├── wizard/          # FastAPI app, templates, TUI
├── engine/          # planner, fit checks, ipam, executor, health, dashboard
├── catalog/
│   ├── schema.json
│   ├── adapter/     # upstream → normalized model, contract tests
│   ├── mapping/     # category groups, class-based resource defaults
│   ├── overlay/     # our enrichment, keyed by upstream slug
│   ├── presets/     # starter-lab.yaml, media.yaml, ...
│   └── snapshot/    # generated at build time — never edited by hand
├── tests/           # unit + QEMU end-to-end
└── docs/            # user guide, catalog adapter guide, preset guide
```

## 21. Testing and CI

- **Catalog adapter contract tests** against captured fixtures from the pinned upstream ref; updating a fixture is a deliberate, reviewable PR.
- **Normalization and grouping snapshots**: app count, category distribution, explicitly listed unmapped IDs, stable slugs across two consecutive upstream refs.
- **Resource fit**: table-driven tests for reserve math, thresholds, `estimated` flags, per-app vs aggregate verdicts, and the deploy-time re-check.
- **Preset integrity**: every preset ID resolves in the snapshot; an upstream rename fails CI instead of the user's install.
- **Lint**: `ruff`, `shellcheck`, `yamllint`, Markdown link check.
- **End-to-end (QEMU/KVM + OVMF)**: boot the built ISO, wait for the wizard, assert the grouped catalog renders, POST the recommended preset on an 8 GB VM and a deliberately oversized plan (expect a 4xx naming the offending apps), then assert containers/VMs exist, health endpoints answer, and the dashboard contains exactly the deployed URLs. Both DHCP and static modes. Nightly, plus on every release tag.
- **Failure injection**: unreachable upstream (snapshot fallback), failed health check, pool exhaustion — each must yield the documented state, not a hang.

## 22. Roadmap

| Milestone | Content | Exit criterion |
|---|---|---|
| M0 — Spike | Answer file + first-boot hook on real hardware and QEMU | Unattended install reaches a custom first-boot script |
| M1 — Installer | ISO build pipeline, `build.toml`, signed artifacts | Reproducible ISO; unattended install on 2 machines |
| M2 — Wizard | Preset flow, catalog browsing, fit panel, plan preview, journal-backed progress | Plan → deploy → summary without a terminal; fit verdicts correct on 8/16/32 GB |
| M3 — Catalog adapter | Upstream sync, normalization, grouping mapping, overlay for the recommended preset, 4–6 presets | Refresh yields the full upstream catalog grouped and linked; presets validate; unmapped apps visible in "Other" |
| M4 — Dashboard | Homepage generation, degraded-state handling | All links correct; failed apps visible, not hidden |
| M5 — Hardening | Idempotent repair, failure injection, fit-check regression suite, security review | Re-run converges; documented threat model |
| M6 — Release | Offline bundle, docs, checksums, GPG signature, v2.0 tag | Definition of done met end-to-end |

## 23. Risks

| Risk | Impact | Mitigation |
|---|---|---|
| Proxmox installer/answer-file schema changes between releases | Build or install breaks | Pin PVE ISO and assistant version; `validate-answer` in CI; upgrade deliberately |
| Upstream catalog layout or metadata schema changes | Sync breaks or apps get grouped wrongly | Adapter isolated with contract tests; pinned ref; fixture update is a reviewed PR |
| Upstream metadata incomplete or inconsistent (missing RAM, disk, category) | Wrong verdicts, mis-grouped apps | Conservative class defaults flagged `estimated`; overlay corrections; monthly audit of the top 50 apps |
| Upstream renames or removes scripts | Presets and saved plans stop resolving | Build-time preset validation; slug alias map; graceful "unavailable" state |
| Catalog refresh fails at install time | Empty or stale menu | Snapshot always embedded; refresh is best-effort with fallback; commit and age shown |
| Upstream installer cannot run unattended | App listed but not deployable | Capability probe at sync time; marked "manual install"; 2–3 real unattended installs contract-tested per release |
| Licensing and trademark | Legal exposure | PVE is AGPLv3 — redistribute unmodified ISO, publish our payload source and a NOTICE file; upstream catalog reused under its license with attribution; Proxmox name used descriptively with a non-affiliation disclaimer |
| Hardware variance (NICs, RAID, UEFI quirks) | Install failures | Document reference hardware; QEMU matrix + at least two physical test machines per release |
| Small hosts overcommit and thrash | Bad first impression | Fit gate blocks hard overcommit; preset `min_ram_gb`/`min_cores` shown before selection |
| Network without DHCP | Machine unreachable after install | Static mode in `build.toml`; console shows the configured address; TUI fallback |
| Dashboard link rot after workload re-IP | Broken start page | Reserved IP pool + `selfhost repair --dashboard` re-render |

## 24. Open decisions

1. **Remaster vs. wrapper ISO** — current plan: `proxmox-auto-install-assistant` remaster. Revisit only if the first-boot hook proves too limited.
2. **LXC-first** — accepted; VMs where the upstream script only offers a VM.
3. **Homepage as default dashboard** — accepted; Homarr as an option, not a fork.
4. **Static address per workload** — accepted; port-mapped single-IP mode is a possible future simplification for constrained LANs.
5. **Wizard language** — English first, i18n hooks in templates from day one.
6. **Catalog refresh policy** — snapshot always embedded, best-effort refresh at first boot. A purely live catalog is rejected: the menu must work offline.
7. **Overlay-only enrichment** — accepted; no forked upstream metadata, upstream stays the source of truth.
8. **Hard caps vs. advisory warnings** — we block only real overcommit (`does not fit`); everything else requires an explicit acknowledgement, not a nag.
9. **VM scope** — deploy any upstream VM script that is unattended-capable; the rest are listed as "manual install", never silently hidden.

## 25. Glossary

- **Answer file** — TOML consumed by the Proxmox unattended installer.
- **Catalog** — normalized, grouped view of Community Helper Scripts apps, produced by the sync adapter.
- **Snapshot** — catalog metadata captured for the pinned upstream ref and embedded in the ISO.
- **Overlay** — additive per-app enrichment (health checks, URLs, icons, dependencies) keyed by upstream slug.
- **Preset** — named, versioned list of upstream app IDs with a hardware floor; a starting point, not a lock.
- **Host facts** — measured CPU, RAM, storage and virtualization state used by the fit checks.
- **Verdict** — `fits` / `tight` / `does not fit`, per app and for the whole plan.
- **Plan** — fully resolved deployment: apps, resources, addresses, order.
- **Journal** — append-only record of executed steps, source of truth for resume/repair.
- **Payload** — everything this project adds to the stock PVE ISO.

---

## Appendix A — Answer file (illustrative)

```toml
[global]
keyboard = "en-us"
country = "us"
fqdn = "pve.home.arpa"
mailto = "admin@example.com"
timezone = "Europe/Berlin"
root-ssh-keys = ["ssh-ed25519 AAAA... build@ci"]
# root-password is injected at build time; never a literal in the repo

[network]
source = "from-dhcp"
# static alternative:
# source = "static"
# cidr = "192.168.1.10/24"
# gateway = "192.168.1.1"
# dns = "192.168.1.1"

[disk-setup]
filesystem = "ext4"
disk_list = ["sda"]
```

Key names follow the pinned assistant's schema and are checked by `validate-answer` during the build.

## Appendix B — Resulting artifacts

| Artifact | Contents |
|---|---|
| `selfhost-v2.iso` | PVE installer + answer file + payload + catalog snapshot + presets, checksum + signature |
| `/var/lib/samohosting_installer/state.json` | Host facts, catalog commit, allocated addresses, per-app status |
| `/var/lib/samohosting_installer/catalog.json` | Normalized, grouped catalog cache for the active ref |
| `/var/lib/samohosting_installer/journal.jsonl` | Step-by-step execution record, including fit verdicts and facts hash |
| `/root/selfhost-credentials.txt` | Generated credentials, 0600 |
| Dashboard `services.yaml` | Generated start page, deterministic from the plan |
| Console/UI summary | URLs, credentials, next steps |

## Appendix C — One-paragraph pitch

*Proxmox Selfhosting Edition ISO v2 is a bootable installer that takes a bare x86-64 machine to a finished home server. It installs Proxmox VE unattended, then reads the Community Helper Scripts catalog to build a grouped menu with a recommended starter preset, checks the selection against the machine's real CPU, RAM and disk, and deploys the chosen apps as isolated LXC containers or VMs — plus a dashboard container with every service already linked. No terminal, no scattered guides, no guessing whether the box can take it: boot the stick, pick a preset or browse the catalog, get a server.*
