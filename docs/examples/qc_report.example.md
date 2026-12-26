# 质检报告样例（脱敏 / Sanitized Example）

> 对应机器可读样例：[qc_report.example.json](qc_report.example.json)（不含真实影片数据、本机路径或密钥）。

| 检查项 | 状态 | 摘要 |
| --- | --- | --- |
| 媒体规格 (`media_specs`) | PASS | MP4 / H.264 1920×1080 @ 24fps / AAC 48kHz |
| 解码完整性 (`decode_integrity`) | PASS | 0 错误 |
| 字幕时轴 (`subtitles`) | PASS | SRT 格式，0 重叠，0 越界 |
| 音画同步 (`audio_sync`) | PASS | 最大偏移 12ms |
| 人工抽听 (`human_review`) | PENDING | 待抽听开头、对白切点、结尾淡出 |

结论：**自动验收通过，待人工抽听／审看**。
