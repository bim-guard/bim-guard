# ADR 0001: Two-Tier Licensing & CGAL-Free Commercial Builds

- **Status:** Accepted (2026-12-27)
- **Owners:** Osama Ata, Malak Yaseen

## Context

BIM-Guard aims to be both:
1. Maximally open for academic research, reproducible benchmarking, and downstream Python/TS package adoption (`JOSS`/`SoftwareX`, Zenodo DOIs, OpenSSF Criticality `0.40+`, 100+ dependent packages).
2. Commercially sustainable for proprietary enterprise deployments, managed cloud (`bim-guard.xyz`), and curated regulatory rule packs.

Additionally, pre-built PyPI `ifcopenshell` wheels can statically link GPL-3.0 CGAL packages (`Arrangement_2`, `Nef_polyhedra`), which creates copyleft exposure if redistributed inside a closed-source commercial container or desktop bundle.

## Decision

1. **Full Platform (`bim-guard/bim-guard`):** Dual-licensed under **GNU AGPL-3.0** + **Commercial License** (with a Contributor License Agreement for external PRs).
   - *Rationale:* AGPL-3.0 is OSI-approved (preserving JOSS and OpenSSF eligibility, unlike BSL or PolyForm Noncommercial), closes the SaaS loophole for unpaid commercial hosting, and guarantees copyright/source attribution.
2. **Core Libraries & Evaluation (`bimguard-core`, `bim-guard-evaluation`):** Licensed under **Apache-2.0** with a mandatory **`NOTICE`** file.
   - *Rationale:* Apache-2.0 §4d legally preserves attribution (`NOTICE`) while allowing startups and researchers to `pip install` compliance engines and benchmarks without copyleft friction.
3. **Commercial / On-Premises Geometry Isolation:** Commercial redistributions must compile IfcOpenShell 0.9+ with `WITH_CGAL=off` using the **Apache-2.0 `manifold`** (or `passthrough`) and **`opencascade` (`LGPL-2.1-only` + `OCCT-exception-1.0`)** backends, bundling `COPYING`, `COPYING.LESSER`, and OCCT notices.
   - *Rationale:* Eliminates GPL-3.0 CGAL contamination in paid on-prem/air-gapped deployments while preserving exact B-Rep fallback via OCCT.
