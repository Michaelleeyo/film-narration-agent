# film-narration-agent

**English** | [中文](README.zh-CN.md)

![CI](../../actions/workflows/ci.yml/badge.svg)

A clean, generic Python toolkit for video narration automation — covering subtitle layout, audio mix & sync checks, NVENC render helpers, caching, local repair plugins, and automated QC. Contains **no** private prompts, editorial rules, tuned thresholds, credentials, or media assets.

## Workflow Overview

```mermaid
flowchart TD
    A[Input Config & Media] --> B[Subtitle Layout]
    A --> C[Audio Mix & Sync]
    B --> D[NVENC Render & Cache]
    C --> D
    D --> E[Automated QC: Specs / Timeline / Loudness / Sync]
    E -->|Issue Found| F[Local Repair Plugins]
    F --> D
    E -->|Pass| G[Output Video & SRT]
```

## Requirements

- **Python**: `3.10+` (recommended `3.11`)
- **FFmpeg / FFprobe**: `6.0+` (must be on `PATH`)
- **GPU (optional)**: NVIDIA GPU + driver + NVENC-enabled FFmpeg for `h264_nvenc` / `hevc_nvenc`

## Directory Layout

```text
film-narration-agent/
├── .github/workflows/ci.yml      # GitHub Actions CI workflow
├── .editorconfig                 # EditorConfig rules
├── .gitattributes                # Git attributes
├── .gitignore                    # Ignore local configs, media & build outputs
├── LICENSE                       # MIT License
├── README.md                     # English documentation
├── README.zh-CN.md               # Chinese documentation
├── local_config/                 # Local config templates (*.example.json)
├── assets/
│   └── example_channel/          # Placeholder docs (writing/style/sound/cover/QC/etc.)
├── episodes/
│   └── EP00-example/             # Sample four-folder episode layout
├── docs/examples/                # Sanitized QC report examples (.md / .json)
└── tools/                        # Generic engineering modules
    ├── subtitle_layout.py        # Subtitle layout
    ├── deferred_subtitle.py      # Deferred subtitles
    ├── qc_subtitles.py           # Subtitle QC
    ├── mix_level_assist.py       # Audio mix level assist
    ├── music_checks.py           # Music checks
    ├── original_sync_checks.py   # Audio-video sync checks
    ├── render_support.py         # NVENC render support
    ├── sdr_cache.py              # SDR cache
    ├── frame_coverage.py         # Frame coverage reuse
    ├── media_digest.py           # Media digest
    ├── layout_tools.py           # Layout helpers
    ├── mosaic_reference.py       # Mosaic reference
    ├── nle_export.py             # NLE export
    ├── repair_support.py         # Repair support
    ├── repair_plugins/           # Local repair plugins
    ├── qc_*.py / video_qc.py     # Automated QC & regression
    ├── qc_config.yaml            # Example QC config (placeholder defaults)
    ├── runtime_support.py        # Runtime support
    ├── dependency_support.py     # Dependency checks
    ├── validation_cache.py       # Validation cache
    ├── vendor/qc-skill/          # Vendored QC library (separate LICENSE)
    ├── tests/                    # Unit tests (9 test_*.py files)
    ├── requirements.txt          # Runtime dependencies
    └── requirements-dev.txt      # Dev & test dependencies
```

## Quick Start

1. **Install dependencies**
   ```bash
   pip install -r tools/requirements.txt
   pip install -r tools/requirements-dev.txt
   ```
2. **Prepare local config & assets**
   - Copy templates in `local_config/` and fill in your own environment paths (real configs are ignored by `.gitignore`).
   - Use `assets/example_channel/` as a placeholder structure for your own assets.
   - Reference `tools/qc_config.yaml` for example QC configuration.
3. **Run tests**
   ```bash
   pytest tools/tests
   ```

## Example Output

Sanitized QC report samples:
- [qc_report.example.md](docs/examples/qc_report.example.md) (human-readable)
- [qc_report.example.json](docs/examples/qc_report.example.json) (machine-readable)

## License

This repository is licensed under the [MIT License](LICENSE). `tools/vendor/qc-skill/` follows its own [LICENSE](tools/vendor/qc-skill/LICENSE).
