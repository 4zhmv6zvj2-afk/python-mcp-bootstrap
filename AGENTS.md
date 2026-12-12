# Repository Navigation

- **Checks, setup, and release flow**: run `python scripts/check.py` before proposing changes; see [CONTRIBUTING.md](CONTRIBUTING.md) for setup, CI status, and draft-first release steps.
- **Failed CI logs**: run `scripts/ci_failed_log.sh [--pr <n> | --run <id>]` to fetch the first failed job log while a matrix run is in progress.
- **Domain language**: see [GLOSSARY.md](GLOSSARY.md) before naming new types, modules, seams, or user-facing terms.
- **Bootstrap contract**: see [docs/contract.md](docs/contract.md) when changing selection, consent, provisioning, verification, or handoff behavior.
- **Version policy**: see [docs/version-policy.md](docs/version-policy.md) when changing Python floor, pin, or CI matrix versions.
- **Consumer vendoring**: see [docs/integration.md](docs/integration.md) when changing `core.py` packaging or `scripts/vendor.py`.
- **Security boundaries**: see [THREAT-MODEL.md](THREAT-MODEL.md) when touching subprocess execution, redaction, consent gates, or handoff.
- **Code review**: read [CODING_STANDARDS.md](CODING_STANDARDS.md) during review.
