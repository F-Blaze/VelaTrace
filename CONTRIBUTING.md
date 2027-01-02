# Contributing to VelaTrace

VelaTrace is maintained by F-Blaze without a support or response-time guarantee. Contributions and forks are welcome under the MIT license. The public remote and main protections are configured, and the alpha has merged. Every new change requires independent PR approval; release acceptance and signing remain pending. See [SECURITY.md](SECURITY.md) for repository settings.

## Local development

Use Python 3.11+ and a virtual environment. The code must also run on Python 3.9, which is KiCad's own on macOS: ruff checks the annotations, and the test suite runs on 3.9 too. From the repository root:

```sh
python -m pip install -e '.[dev]'
python -m ruff check src tests launch.py
python -m pytest
python -m velatrace --demo
```

Use `QT_QPA_PLATFORM=offscreen` on a headless host. Normal tests need no key or running editor. Native Freerouting and KiCad CLI tests skip unless explicitly configured; follow [testing.md](docs/testing.md) to run them. A skip is not a passed integration test. Never submit API keys, confidential boards, provider responses or private recovery backups as fixtures. Fixtures must be authored for this project or have an explicit compatible license and provenance.

Install from a tagged release when available; cloning `main` is for testers. Development checkouts may be used for local review and synthetic tests. Do not recommend `main` or a feature branch to end users.

## Changes and review

Create a focused branch and PR with the problem, changed behavior, relevant validation and remaining limitations. Every change to `main`, including maintainer work, requires independent review, passing required CI/CodeQL checks and resolved discussions. Do not bypass protection, directly push to `main`, self-approve or treat an agent's review as a GitHub approval. Bootstrap commits in this local repository still need independent PR review before release.

[CODEOWNERS](.github/CODEOWNERS) names the responsible owner and explicitly covers subprocesses, network transport, filesystem writes and installation surfaces. GitHub requires code-owner approval. F-Blaze-authored PRs need a trusted second owner/reviewer with the necessary repository access; the current file still lists only F-Blaze. Add the maintainer's trusted reviewer without disabling the requirement.

Changes involving shell/subprocess calls, network calls, writes outside the project folder or install scripts must explain the input trust boundary, allowed destinations, credential handling and failure behavior. Identify new such paths in CODEOWNERS. Runtime subprocesses must use argument arrays, avoid shells, sanitize environments and have deadlines. Provider calls must retain consent, endpoint restrictions, output/call caps and bounded retries. Any broader permission or destination needs an explicit design review.

## Implementation boundaries

- Use official `kicad-python` IPC (KiCad 10 is the tested version; KiCad 9 is untested); do not add SWIG/`pcbnew` fallbacks. Check capabilities against the actual server version.
- Treat all design fields, labels and model output as untrusted. Preserve the prompt boundary and plain-text UI. No model-generated commands, URLs, arithmetic or arbitrary tools.
- Keep audit rule checks deterministic, local and conservative (a wrong finding costs the user time); add a positive and a negative test per rule.
- Confirm corrected component functions before classification, and confirm the actual token estimate before the run. Compute flags, totals, savings and tokens in code. A verdict never authorizes component deletion.
- **Route board** uses Vela-routing (MIT, `vela_router.py`); keep it free of Freerouting code. For the research benchmarks that still run Freerouting, keep it pinned and unmodified: each run uses an MIT launcher (`WarmRouter.java`, compiled class committed) that loads the separately downloaded, unmodified GPLv3 Freerouting JAR in the same JVM; VelaTrace does not ship or modify the JAR. Whether this is a combined work is an open question the maintainer is reviewing, so do not copy Freerouting code into the repository or bundle the JAR, and keep the launcher source in the repo. Any future distribution of the JAR must retain its GPLv3 license and satisfy applicable distribution obligations.
- Route only within confirmed constraints and existing stackup. Refuse unsupported or ambiguous SES in full. Never partially apply geometry or silently drop a constraint.
- Send every live board mutation through the backup/refusal/transaction boundary, including preview cleanup. Preserve foreign items, exact ownership, stale-state checks and uncertain-outcome blocking. Do not weaken comparisons merely to make a test pass.
- No backend or telemetry. Do not persist keys or silently expand provider-side processing. Update the notice version and documentation when disclosure meaning changes.

Tests should target observable behavior and meaningful failure cases. Include bulk/decoupling nonredundancy, duplicate sensors, malformed SES refusal, missing runtime startup failure and safety regressions when changing those areas. Add native evidence for changes at SDK/CLI/router boundaries. See [write-safety acceptance](docs/write-safety.md) before changing transaction semantics.

## Release preparation

Follow the maintainer notes in [docs/internal](docs/internal/) (repository security setup and build status). Scan the entire reachable history and release contents for secrets, review dependency changes, verify package license/probe contents and complete live editor/provider acceptance. Only create a signed annotated release tag after all changes have been merged through reviewed PRs. Publish the signing identity through a trusted channel; never fabricate a tag, fingerprint or successful check. A failed or pending gate blocks release.

The Plugin and Content Manager zip and the demo-board zip are built from committed files with `python scripts/build_pcm_zip.py --tag <tag> --pcm-version <version>` (standard library only; writes `dist/` including `metadata-repo.json` with the download URL, SHA-256 and sizes filled in; repeated builds are byte-identical). `pcm/metadata.json` is the source of the listing text. Put the zip's SHA-256 in the release notes and upload `dist/SHA256SUMS` with the zips: VelaTrace's one-click **Update** checks the zip against it and refuses a release without it.

Do not put security-sensitive details in public issues. Use GitHub's enabled private vulnerability reporting, as described in [SECURITY.md](SECURITY.md).
