#!/usr/bin/env python3
"""Send GitHub event notifications to Feishu P2P recipients only."""

from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

FEISHU_BASE = "https://open.feishu.cn/open-apis"


def api_request(
    method: str, url: str, data: dict[str, Any] | None = None, token: str | None = None
) -> tuple[int, dict[str, Any]]:
    headers = {"Content-Type": "application/json; charset=utf-8"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    body = None if data is None else json.dumps(data, ensure_ascii=False).encode("utf-8")
    request = urllib.request.Request(url, data=body, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            return response.getcode(), json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="replace")
        try:
            parsed = json.loads(raw)
        except Exception:
            parsed = {"code": exc.code, "msg": "non-JSON API error"}
        return exc.code, parsed


def normalize_mapping(raw_mapping: Any) -> dict[str, tuple[str, str]]:
    if not isinstance(raw_mapping, dict):
        raise ValueError("github_user_email_map must be an object")
    normalized: dict[str, tuple[str, str]] = {}
    for login, email in raw_mapping.items():
        if not isinstance(login, str) or not isinstance(email, str):
            raise ValueError("mapping keys and values must be strings")
        key = login.casefold()
        value = (login, email.strip())
        if not value[1] or (key in normalized and normalized[key] != value):
            raise ValueError(f"ambiguous or empty mapping for {login}")
        normalized[key] = value
    return normalized


def select_actor(
    event_name: str,
    event: dict[str, Any],
    fallback_actor: str,
    replay_actor: str = "",
) -> tuple[str, str, list[str]]:
    """Return mapping login, display pusher/reviewer, and reliability gaps."""
    if replay_actor:
        return replay_actor, replay_actor, []

    sender = str((event.get("sender") or {}).get("login") or fallback_actor).strip()
    if event_name != "push":
        return sender, sender, ([] if sender else ["missing_event_sender"])

    pusher = str((event.get("pusher") or {}).get("name") or "").strip()
    gaps: list[str] = []
    if not sender:
        gaps.append("missing_push_sender")
    if not pusher:
        gaps.append("missing_push_pusher")
    if sender and pusher and sender.casefold() != pusher.casefold():
        gaps.append("push_sender_pusher_mismatch")
        return "", pusher, gaps
    return sender or pusher, pusher or sender, gaps


def build_event_summary(
    event_name: str,
    event: dict[str, Any],
    repo_name: str,
    repo_url: str,
    sha: str,
    replay_url: str = "",
    replay_message: str = "",
) -> dict[str, str]:
    action = str(event.get("action") or "")
    if event_name == "push":
        branch = str(event.get("ref") or "").removeprefix("refs/heads/")
        head = event.get("head_commit") or {}
        message = str(head.get("message") or "").strip() or "无提交说明"
        url = str(event.get("compare") or head.get("url") or "")
        if not url and sha:
            url = f"{repo_url}/commit/{sha}"
        return {
            "title": f"📦 {repo_name} 推送通知",
            "event_label": "代码推送",
            "detail": f"分支：{branch or 'unknown'}\n提交：{message}",
            "url": url or repo_url,
            "action": action,
        }
    if event_name == "pull_request_review":
        review = event.get("review") or {}
        pull = event.get("pull_request") or {}
        state = str(review.get("state") or action or "submitted")
        body = str(review.get("body") or "").strip() or "无评审意见"
        return {
            "title": f"🔎 {repo_name} 代码评审通知",
            "event_label": f"评审 {state}",
            "detail": f"PR：{pull.get('title') or 'unknown'}\n意见：{body}",
            "url": str(review.get("html_url") or pull.get("html_url") or repo_url),
            "action": action,
        }
    return {
        "title": f"🧪 {repo_name} 私聊通知",
        "event_label": "手动补发" if replay_message else "手动验证",
        "detail": replay_message or "GitHub Actions 私聊通知链路验证",
        "url": replay_url or repo_url,
        "action": action,
    }


def build_card(
    summary: dict[str, str], actor_display: str, event_name: str, roles: list[str]
) -> dict[str, Any]:
    role_text = " / ".join(roles)
    return {
        "config": {"wide_screen_mode": True},
        "header": {
            "title": {"tag": "plain_text", "content": summary["title"]},
            "template": "blue",
        },
        "elements": [
            {
                "tag": "div",
                "text": {
                    "tag": "lark_md",
                    "content": (
                        f"**事件：** {summary['event_label']}\n"
                        f"**实际操作人：** {actor_display or 'unknown'}\n"
                        f"**接收身份：** {role_text}\n\n"
                        f"{summary['detail']}"
                    ),
                },
            },
            {
                "tag": "action",
                "actions": [
                    {
                        "tag": "button",
                        "text": {"tag": "plain_text", "content": "查看 GitHub"},
                        "type": "primary",
                        "url": summary["url"],
                    }
                ],
            },
            {
                "tag": "note",
                "elements": [
                    {
                        "tag": "plain_text",
                        "content": f"event={event_name} · 仅私聊发送，不使用群聊兜底",
                    }
                ],
            },
        ],
    }


def resolve_open_ids(token: str, emails: list[str]) -> tuple[dict[str, str], str]:
    unique_emails = list(dict.fromkeys(email for email in emails if email))
    if not unique_emails:
        return {}, "no_email_to_resolve"
    code, result = api_request(
        "POST",
        f"{FEISHU_BASE}/contact/v3/users/batch_get_id?user_id_type=open_id",
        {"emails": unique_emails, "include_resigned": False},
        token,
    )
    if code != 200 or result.get("code") != 0:
        return {}, f"contact_lookup_failed:{result.get('code')}"
    resolved: dict[str, str] = {}
    for user in result.get("data", {}).get("user_list", []):
        email = str(user.get("email") or "").casefold()
        open_id = str(user.get("user_id") or "")
        if email and open_id:
            resolved[email] = open_id
    return resolved, ""


def add_recipient(
    recipients: dict[str, list[str]], open_id: str, role: str
) -> None:
    if not open_id:
        return
    roles = recipients.setdefault(open_id, [])
    if role not in roles:
        roles.append(role)


def write_outputs(gap: bool, reason: str) -> None:
    output_path = os.environ.get("GITHUB_OUTPUT")
    if output_path:
        with open(output_path, "a", encoding="utf-8") as handle:
            handle.write(f"gap={'true' if gap else 'false'}\n")
            handle.write(f"gap_reason={reason.replace(chr(10), ' ')}\n")


def main() -> int:
    event_path = Path(os.environ["GITHUB_EVENT_PATH"])
    event = json.loads(event_path.read_text(encoding="utf-8"))
    event_name = os.environ.get("GITHUB_EVENT_NAME", "")
    repo_name = os.environ.get("REPO_NAME", "")
    repo_url = os.environ.get("REPO_URL", "")
    fallback_actor = os.environ.get("ACTOR", "")
    replay_actor = os.environ.get("REPLAY_ACTOR", "").strip()
    replay_pusher_only = os.environ.get("REPLAY_PUSHER_ONLY", "false").lower() == "true"

    config = json.loads(os.environ["FEISHU_NOTIFICATION_CONFIG"])
    admin_email = str(config.get("admin_email") or "").strip()
    mapping = normalize_mapping(config.get("github_user_email_map"))
    if not admin_email:
        raise ValueError("admin_email is required")

    actor_login, actor_display, gaps = select_actor(
        event_name, event, fallback_actor, replay_actor
    )
    actor_entry = mapping.get(actor_login.casefold()) if actor_login else None
    actor_email = actor_entry[1] if actor_entry else ""
    if not actor_entry:
        gaps.append(f"missing_github_to_feishu_mapping:{actor_login or actor_display or 'unknown'}")

    code, token_result = api_request(
        "POST",
        f"{FEISHU_BASE}/auth/v3/tenant_access_token/internal",
        {
            "app_id": os.environ["FEISHU_APP_ID"],
            "app_secret": os.environ["FEISHU_APP_SECRET"],
        },
    )
    if code != 200 or token_result.get("code") != 0:
        gaps.append(f"tenant_token_failed:{token_result.get('code')}")
        token = ""
    else:
        token = str(token_result["tenant_access_token"])

    resolved: dict[str, str] = {}
    if token:
        resolved, lookup_gap = resolve_open_ids(token, [admin_email, actor_email])
        if lookup_gap:
            gaps.append(lookup_gap)

    admin_open_id = resolved.get(admin_email.casefold(), "")
    actor_open_id = resolved.get(actor_email.casefold(), "") if actor_email else ""
    if not admin_open_id and not replay_pusher_only:
        gaps.append("admin_target_unresolved")
    if actor_entry and not actor_open_id:
        gaps.append(f"actor_target_unresolved:{actor_login}")

    recipients: dict[str, list[str]] = {}
    if not replay_pusher_only:
        add_recipient(recipients, admin_open_id, "Samuel 管理员")
    add_recipient(recipients, actor_open_id, "实际推送/评审人")

    summary = build_event_summary(
        event_name,
        event,
        repo_name,
        repo_url,
        os.environ.get("GITHUB_SHA", ""),
        os.environ.get("REPLAY_EVENT_URL", ""),
        os.environ.get("REPLAY_MESSAGE", ""),
    )
    sent: list[str] = []
    for open_id, roles in recipients.items():
        card = build_card(summary, actor_display, event_name, roles)
        code, result = api_request(
            "POST",
            f"{FEISHU_BASE}/im/v1/messages?receive_id_type=open_id",
            {
                "receive_id": open_id,
                "msg_type": "interactive",
                "content": json.dumps(card, ensure_ascii=False),
            },
            token,
        )
        if code == 200 and result.get("code") == 0:
            sent.extend(roles)
        else:
            gaps.append(f"dm_send_failed:{'+'.join(roles)}:{result.get('code')}")

    required_roles = ["实际推送/评审人"] if replay_pusher_only else ["Samuel 管理员", "实际推送/评审人"]
    for role in required_roles:
        if role not in sent:
            gaps.append(f"required_recipient_not_sent:{role}")

    gaps = list(dict.fromkeys(gaps))
    gap_payload = {
        "repository": os.environ.get("GITHUB_REPOSITORY", ""),
        "event_name": event_name,
        "event_action": summary.get("action", ""),
        "actor_login": actor_login,
        "pusher_display": actor_display,
        "run_id": os.environ.get("GITHUB_RUN_ID", ""),
        "sha": os.environ.get("GITHUB_SHA", ""),
        "event_url": summary["url"],
        "replay_pusher_only": replay_pusher_only,
        "sent_roles": sent,
        "gaps": gaps,
        "replay": {
            "replay_actor": actor_login,
            "replay_pusher_only": True,
            "replay_event_url": summary["url"],
            "replay_message": summary["detail"],
        },
    }
    Path("notification-gap.json").write_text(
        json.dumps(gap_payload, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    write_outputs(bool(gaps), ";".join(gaps))

    print(f"recipient_count={len(recipients)}")
    print(f"sent_roles={','.join(sent)}")
    print(f"mapping_actor={actor_login or 'unresolved'}")
    if gaps:
        print(f"notification_gaps={';'.join(gaps)}")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        write_outputs(True, f"unhandled:{type(exc).__name__}")
        Path("notification-gap.json").write_text(
            json.dumps(
                {
                    "repository": os.environ.get("GITHUB_REPOSITORY", ""),
                    "event_name": os.environ.get("GITHUB_EVENT_NAME", ""),
                    "actor_login": os.environ.get("ACTOR", ""),
                    "gaps": [f"unhandled:{type(exc).__name__}"],
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
        print(f"notifier_error={type(exc).__name__}: {exc}", file=sys.stderr)
        raise SystemExit(0)
