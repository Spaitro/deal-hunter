"""Alert delivery: Discord, Telegram, ntfy, Pushover, generic webhook, email, Linux desktop."""
from __future__ import annotations

import asyncio
import html
import shutil
import smtplib
import ssl
import subprocess
import time
from email.message import EmailMessage
from typing import Any

import httpx

KIND_LABEL = {
    "new": "🆕 New open-box",
    "drop": "📉 Price drop",
    "back": "🔁 Back in stock",
    "low": "🏆 All-time low",
    "test": "🧪 Test alert",
}


def money(v: float | None) -> str:
    return "—" if v is None else f"${v:,.2f}"


def headline(a: dict) -> str:
    return f"{KIND_LABEL.get(a['kind'], a['kind'])}: {money(a['price'])} ({a['pct']:.0f}% off) · score {a['score']:.0f}"


def body_lines(a: dict) -> list[str]:
    lines = [a["name"], f"Condition: {a['condition'].title()}  ·  Open-box {money(a['price'])}  ·  New {money(a['ref'])}"]
    if a.get("prev_price") and a["kind"] in ("drop", "low"):
        lines.append(f"Was {money(a['prev_price'])} → now {money(a['price'])}")
    lines.append(f"You save {money(a['savings'])} ({a['pct']:.1f}%)  ·  Deal score {a['score']:.0f}/100 {a.get('label', '')}")
    if a.get("rating"):
        lines.append(f"Rating {a['rating']}★ ({a.get('review_count') or 0} reviews)")
    if a.get("watches"):
        lines.append("Watch: " + ", ".join(a["watches"]))
    return lines


def in_quiet_hours(s: dict) -> bool:
    start, end = s.get("quiet_start") or "", s.get("quiet_end") or ""
    if not start or not end:
        return False
    try:
        now = time.localtime()
        n = now.tm_hour * 60 + now.tm_min
        sh, sm = map(int, start.split(":"))
        eh, em = map(int, end.split(":"))
        a, b = sh * 60 + sm, eh * 60 + em
        return a <= n < b if a <= b else (n >= a or n < b)
    except ValueError:
        return False


class Notifier:
    def __init__(self):
        self.http = httpx.AsyncClient(timeout=20)

    async def close(self):
        await self.http.aclose()

    def channels(self, s: dict) -> list[str]:
        ch = []
        if s.get("notify_desktop") and shutil.which("notify-send"):
            ch.append("desktop")
        if s.get("discord_webhook"):
            ch.append("discord")
        if s.get("telegram_bot_token") and s.get("telegram_chat_id"):
            ch.append("telegram")
        if s.get("ntfy_url"):
            ch.append("ntfy")
        if s.get("pushover_user") and s.get("pushover_token"):
            ch.append("pushover")
        if s.get("webhook_url"):
            ch.append("webhook")
        if s.get("email_to") and s.get("smtp_host"):
            ch.append("email")
        return ch

    async def send_batch(self, s: dict, alerts: list[dict], only: str | None = None) -> dict[str, str]:
        """Deliver a scan's alerts. Returns {channel: 'ok' | error}."""
        if not alerts:
            return {}
        channels = [only] if only else self.channels(s)
        cap = max(1, int(s.get("max_push_per_scan") or 8))
        top = sorted(alerts, key=lambda a: -a["score"])
        single, rest = top[:cap], top[cap:]
        results: dict[str, str] = {}

        async def run(ch: str):
            try:
                if ch == "email":
                    await asyncio.to_thread(self._email, s, top)
                    results[ch] = "ok"
                    return
                fn = getattr(self, "_" + ch)
                for a in single:
                    await fn(s, a)
                if rest:
                    await fn(s, self._digest(rest))
                results[ch] = "ok"
            except Exception as e:  # noqa: BLE001 — report any channel failure to the UI
                results[ch] = f"{type(e).__name__}: {e}"[:300]

        await asyncio.gather(*(run(c) for c in channels))
        return results

    @staticmethod
    def _digest(rest: list[dict]) -> dict:
        best = rest[0]
        return {
            **best, "kind": "digest", "digest": True,
            "name": f"+{len(rest)} more open-box deals",
            "lines": [f"{money(a['price'])} ({a['pct']:.0f}% off, score {a['score']:.0f}) — {a['name'][:70]}" for a in rest[:15]],
        }

    @staticmethod
    def _text(a: dict) -> tuple[str, str]:
        if a.get("digest"):
            return a["name"], "\n".join(a["lines"]) + ("\n…" if len(a["lines"]) >= 15 else "")
        return headline(a), "\n".join(body_lines(a))

    # ---- channels --------------------------------------------------------
    async def _desktop(self, s: dict, a: dict):
        title, body = self._text(a)
        await asyncio.to_thread(
            subprocess.run,
            ["notify-send", "-a", "Open-Box Watcher", "-u", "critical" if a["score"] >= 85 else "normal",
             title, body[:500]],
            check=True, timeout=10,
        )

    async def _discord(self, s: dict, a: dict):
        title, body = self._text(a)
        color = 0xFF3B30 if a["score"] >= 85 else 0xFFB800 if a["score"] >= 70 else 0x2D7FF9
        embed: dict[str, Any] = {"title": title[:256], "description": body[:4000], "color": color}
        if not a.get("digest"):
            embed["url"] = a["url"]
            if a.get("image"):
                embed["thumbnail"] = {"url": a["image"]}
        r = await self.http.post(s["discord_webhook"], json={"username": "Open-Box Watcher", "embeds": [embed]})
        r.raise_for_status()

    async def _telegram(self, s: dict, a: dict):
        title, body = self._text(a)
        text = f"<b>{html.escape(title)}</b>\n{html.escape(body)}"
        if not a.get("digest"):
            text += f'\n<a href="{html.escape(a["url"])}">Open on Best Buy</a>'
        r = await self.http.post(
            f"https://api.telegram.org/bot{s['telegram_bot_token']}/sendMessage",
            json={"chat_id": s["telegram_chat_id"], "text": text[:4000], "parse_mode": "HTML",
                  "disable_web_page_preview": bool(a.get("digest"))},
        )
        if r.status_code != 200:
            raise RuntimeError(r.text[:200])

    async def _ntfy(self, s: dict, a: dict):
        title, body = self._text(a)
        headers = {
            "Title": title.encode("utf-8").decode("latin-1", "ignore") or "Open-box deal",
            "Priority": "5" if a["score"] >= 85 else "4" if a["score"] >= 70 else "3",
            "Tags": "shopping_cart",
        }
        if not a.get("digest"):
            headers["Click"] = a["url"]
            if a.get("image"):
                headers["Attach"] = a["image"]
        if s.get("ntfy_token"):
            headers["Authorization"] = f"Bearer {s['ntfy_token']}"
        # headers must be latin-1; put the full UTF-8 title in the body too
        r = await self.http.post(s["ntfy_url"], content=f"{title}\n{body}".encode(), headers=headers)
        r.raise_for_status()

    async def _pushover(self, s: dict, a: dict):
        title, body = self._text(a)
        data = {"token": s["pushover_token"], "user": s["pushover_user"], "title": title[:250],
                "message": body[:1000], "priority": 1 if a["score"] >= 85 else 0}
        if not a.get("digest"):
            data.update(url=a["url"], url_title="Open on Best Buy")
        r = await self.http.post("https://api.pushover.net/1/messages.json", data=data)
        r.raise_for_status()

    async def _webhook(self, s: dict, a: dict):
        r = await self.http.post(s["webhook_url"], json={"event": "openbox_deal", **a})
        r.raise_for_status()

    @staticmethod
    def _email(s: dict, alerts: list[dict]):
        msg = EmailMessage()
        best = alerts[0]
        msg["Subject"] = (f"{len(alerts)} open-box deals — best: {best['pct']:.0f}% off {best['name'][:60]}"
                          if len(alerts) > 1 else headline(best) + " — " + best["name"][:60])
        msg["From"] = s.get("email_from") or s.get("smtp_user") or s["email_to"]
        msg["To"] = s["email_to"]
        text = "\n\n".join("\n".join([headline(a), *body_lines(a), a["url"]]) for a in alerts)
        msg.set_content(text)
        rows = "".join(
            f'<tr><td style="padding:8px">{f"<img src={html.escape(a["image"])!r} width=90>" if a.get("image") else ""}</td>'
            f'<td style="padding:8px"><a href="{html.escape(a["url"])}"><b>{html.escape(a["name"])}</b></a><br>'
            f'{html.escape(KIND_LABEL.get(a["kind"], a["kind"]))} · {html.escape(a["condition"].title())}<br>'
            f'<b style="font-size:18px">{money(a["price"])}</b> <s>{money(a["ref"])}</s> '
            f'<b style="color:#0a8">-{a["pct"]:.0f}%</b> · save {money(a["savings"])} · score {a["score"]:.0f}</td></tr>'
            for a in alerts
        )
        msg.add_alternative(f"<html><body><table>{rows}</table></body></html>", subtype="html")
        port = int(s.get("smtp_port") or 587)
        ctx = ssl.create_default_context()
        if port == 465:
            srv = smtplib.SMTP_SSL(s["smtp_host"], port, context=ctx, timeout=30)
        else:
            srv = smtplib.SMTP(s["smtp_host"], port, timeout=30)
            if s.get("smtp_tls", True):
                srv.starttls(context=ctx)
        with srv:
            if s.get("smtp_user"):
                srv.login(s["smtp_user"], s.get("smtp_password") or "")
            srv.send_message(msg)
