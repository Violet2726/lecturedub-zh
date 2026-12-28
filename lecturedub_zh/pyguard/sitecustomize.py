"""Bootstrap only for ordinary Python descendants of a Windows inference process."""

import os

if os.name == "nt" and os.environ.get("LECTUREDUB_ZH_OFFLINE") == "1":
    try:
        from lecturedub_zh.offline import deny_ip

        deny_ip()
    except Exception as exc:
        # Python normally logs sitecustomize errors and continues without the hook.
        raise SystemExit("无法初始化本地推理的离线限制。") from exc
