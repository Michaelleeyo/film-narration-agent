# film-narration-agent

[English](README.md) | **中文**

![CI](../../actions/workflows/ci.yml/badge.svg)

视频解说制作自动化工具集（纯通用工程件公开版），包含字幕排版、混音与音画同步检测、NVENC 渲染辅助、缓存管理、局部修复插件与自动质检模块。**不包含**任何私有提示词、编辑规则、调参阈值、密钥或音视频素材。

## 流程示意

```mermaid
flowchart TD
    A[输入配置与素材] --> B[字幕分条与排版]
    A --> C[混音与音画同步]
    B --> D[NVENC 渲染与缓存]
    C --> D
    D --> E[自动质检: 规格/时轴/响度/同步]
    E -->|发现问题| F[局部修复插件]
    F --> D
    E -->|通过| G[输出成片与 SRT]
```

## 环境要求

- **Python**：`3.10+`（推荐 `3.11`）
- **FFmpeg / FFprobe**：`6.0+`（需加入系统 `PATH`）
- **GPU（可选）**：如需启用 `h264_nvenc` / `hevc_nvenc` 硬件编码，需安装 NVIDIA 驱动及支持 NVENC 的 FFmpeg 构建

## 目录结构

```text
film-narration-agent/
├── .github/workflows/ci.yml      # GitHub Actions 持续集成工作流
├── .editorconfig                 # 编码与缩进规范
├── .gitattributes                # 行尾与文本属性
├── .gitignore                    # 忽略本地配置、媒体与构建产物
├── LICENSE                       # MIT 许可证
├── README.md                     # 英文说明文档
├── README.zh-CN.md               # 中文说明文档
├── local_config/                 # 本地配置模板（*.example.json）
├── assets/
│   └── example_channel/          # 栏目文档示例骨架（仅标题与占位）
├── episodes/
│   └── EP00-example/             # 单期作品四目录结构示例
├── docs/examples/                # 脱敏质检报告样例（.md / .json）
└── tools/                        # 通用工程模块
    ├── subtitle_layout.py        # 字幕分条与排版
    ├── deferred_subtitle.py      # 延迟字幕处理
    ├── qc_subtitles.py           # 字幕质检
    ├── mix_level_assist.py       # 混音与响度辅助
    ├── music_checks.py           # 配乐检查
    ├── original_sync_checks.py   # 原声与音画同步校验
    ├── render_support.py         # NVENC 渲染支持
    ├── sdr_cache.py              # SDR 缓存管理
    ├── frame_coverage.py         # 帧覆盖复用
    ├── media_digest.py           # 媒体摘要
    ├── layout_tools.py           # 版式辅助
    ├── mosaic_reference.py       # 局部遮罩参考
    ├── nle_export.py             # NLE 时间线导出
    ├── repair_support.py         # 修复支撑模块
    ├── repair_plugins/           # 局部修复插件
    ├── qc_*.py / video_qc.py     # 自动质检与回归
    ├── qc_config.yaml            # 质检配置示例（占位默认值）
    ├── runtime_support.py        # 运行环境支撑
    ├── dependency_support.py     # 依赖检查支撑
    ├── validation_cache.py       # 校验缓存
    ├── vendor/qc-skill/          # 内嵌质检库（独立 LICENSE）
    ├── tests/                    # 单元测试（9 个 test_*.py 文件）
    ├── requirements.txt          # 运行依赖
    └── requirements-dev.txt      # 开发与测试依赖
```

## 快速上手

1. **安装依赖**
   ```bash
   pip install -r tools/requirements.txt
   pip install -r tools/requirements-dev.txt
   ```
2. **准备本地配置与资产**
   - 复制 `local_config/` 中的模板并填入你的本机路径（真实配置会被 `.gitignore` 忽略）。
   - 参考 `assets/example_channel/` 放置你自己的栏目资产。
   - 参考 `tools/qc_config.yaml` 配置质检参数。
3. **运行测试**
   ```bash
   pytest tools/tests
   ```

## 示例输出

脱敏质检报告样例：
- [qc_report.example.md](docs/examples/qc_report.example.md)（人类可读版）
- [qc_report.example.json](docs/examples/qc_report.example.json)（机器可读版）

## 许可证

本项目主体采用 [MIT License](LICENSE)。`tools/vendor/qc-skill/` 遵循其自带的 [LICENSE](tools/vendor/qc-skill/LICENSE)。
