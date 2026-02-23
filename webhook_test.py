"""
Genesys Webhook Latency Test Server
====================================
Meet trigger latency en recording availability latency voor het
Gazelle Automated Call Logging project.

Gebruik:
    1. python webhook_test.py
    2. ngrok http 8000
    3. Geef ngrok URL + /webhook aan Tijmen
    4. Bekijk resultaten op /results of /report
"""

import asyncio
import json
import statistics
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse

# ---------------------------------------------------------------
# Config
# ---------------------------------------------------------------
GENESYS_BASE_URL = "https://api.mypurecloud.de"
RECORDING_POLL_INTERVAL = 5  # seconden
RECORDING_MAX_POLLS = 60  # max 5 minuten
RESULTS_FILE = Path(__file__).parent / "latency_results.json"

# Via /config endpoint in te stellen
GENESYS_TOKEN: str | None = None

# ---------------------------------------------------------------
# App
# ---------------------------------------------------------------
app = FastAPI(
    title="Genesys Latency Tester",
    description=(
        "Webhook endpoint voor het meten van " "Genesys trigger- en recording-latency"
    ),
)

# In-memory opslag (wordt ook naar disk geschreven)
measurements: list[dict[str, Any]] = []


# ---------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------
def _load_results() -> None:
    """Laad eerdere resultaten van disk."""
    global measurements
    if RESULTS_FILE.exists():
        try:
            measurements = json.loads(RESULTS_FILE.read_text())
            print(
                f"[startup] {len(measurements)} eerdere "
                f"metingen geladen van {RESULTS_FILE}"
            )
        except Exception as exc:
            print(f"[startup] Kon resultaten niet laden: {exc}")


def _save_results() -> None:
    """Schrijf resultaten naar disk (persistent)."""
    try:
        RESULTS_FILE.write_text(json.dumps(measurements, indent=2, default=str))
    except Exception as exc:
        print(f"[save] Fout bij opslaan: {exc}")


def _parse_event_timestamp(payload: dict[str, Any]) -> float | None:
    """
    Probeer de event-timestamp uit de payload te halen.
    Meerdere mogelijke veldnamen worden geprobeerd.
    """
    candidate_keys = [
        "eventDateTime",
        "eventTime",
        "event_time",
        "event_date_time",
        "timestamp",
        "createdDate",
        "eventBody.disconnectTime",
    ]

    for key in candidate_keys:
        value: Any = payload
        for part in key.split("."):
            if isinstance(value, dict):
                value = value.get(part)
            else:
                value = None
                break

        if value is None:
            continue

        if isinstance(value, str):
            try:
                dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
                return dt.timestamp()
            except ValueError:
                continue
        elif isinstance(value, (int, float)):
            if value > 1e12:
                return value / 1000.0
            return float(value)

    return None


def _extract_conversation_id(
    payload: dict[str, Any],
) -> str | None:
    """Zoek het conversationId in de payload."""
    candidate_keys = [
        "conversationId",
        "conversation_id",
        "id",
        "eventBody.conversationId",
        "eventBody.id",
        "topicName",
    ]

    for key in candidate_keys:
        value: Any = payload
        for part in key.split("."):
            if isinstance(value, dict):
                value = value.get(part)
            else:
                value = None
                break

        if value and isinstance(value, str):
            if key == "topicName" and "conversation." in value:
                parts = value.split(".")
                for i, p in enumerate(parts):
                    if p == "conversation" and i + 1 < len(parts):
                        return parts[i + 1]
            elif key != "topicName":
                return value

    return None


def _latency_color(seconds: float) -> str:
    """Bepaal kleur op basis van beslismatrix."""
    if seconds < 15:
        return "groen"
    elif seconds < 30:
        return "geel"
    elif seconds < 60:
        return "oranje"
    else:
        return "rood"


def _color_emoji(color: str) -> str:
    mapping = {
        "groen": "🟢",
        "geel": "🟡",
        "oranje": "🟠",
        "rood": "🔴",
    }
    return mapping.get(color, "⚪")


def _compute_stats(values: list[float]) -> dict[str, Any]:
    """Bereken statistieken voor een lijst floats."""
    if not values:
        return {}
    sv = sorted(values)
    n = len(sv)
    p90_idx = int(n * 0.9)
    p95_idx = int(n * 0.95)
    return {
        "count": n,
        "mean": round(statistics.mean(sv), 2),
        "median": round(statistics.median(sv), 2),
        "min": round(min(sv), 2),
        "max": round(max(sv), 2),
        "stdev": round(statistics.stdev(sv), 2) if n > 1 else 0,
        "p90": round(sv[p90_idx] if n >= 2 else sv[-1], 2),
        "p95": round(sv[p95_idx] if n >= 2 else sv[-1], 2),
    }


# ---------------------------------------------------------------
# Recording poller (async background task)
# ---------------------------------------------------------------
async def _poll_recording(
    conversation_id: str,
    measurement_index: int,
) -> None:
    """
    Poll de Genesys Recording API totdat de recording
    beschikbaar is. Update de measurement in-place.
    """
    if not GENESYS_TOKEN:
        m = measurements[measurement_index]
        m["recording_status"] = "skipped_no_token"
        m["recording_note"] = (
            "Geen Genesys token geconfigureerd. " "Stel in via POST /config"
        )
        _save_results()
        print(f"[recording] Skipping poll voor " f"{conversation_id} — geen token")
        return

    url = f"{GENESYS_BASE_URL}/api/v2/conversations" f"/{conversation_id}/recordings"
    headers = {"Authorization": f"Bearer {GENESYS_TOKEN}"}

    poll_start = time.time()
    polls = 0

    async with httpx.AsyncClient(timeout=30) as client:
        while polls < RECORDING_MAX_POLLS:
            polls += 1
            try:
                resp = await client.get(url, headers=headers)
                print(
                    f"[recording] Poll #{polls} voor "
                    f"{conversation_id}: "
                    f"status={resp.status_code}"
                )

                if resp.status_code == 200:
                    data = resp.json()
                    entities = (
                        data if isinstance(data, list) else data.get("entities", [])
                    )
                    for entity in entities:
                        has_media = entity.get("mediaUris") or entity.get("media_uris")
                        if has_media:
                            rec_time = time.time()
                            rec_lat = round(rec_time - poll_start, 2)
                            _update_recording_found(
                                measurement_index,
                                rec_lat,
                                polls,
                            )
                            print(
                                f"[recording] Beschikbaar "
                                f"voor {conversation_id} "
                                f"na {rec_lat}s "
                                f"({polls} polls)"
                            )
                            return

                elif resp.status_code == 404:
                    pass
                else:
                    print(
                        f"[recording] Status "
                        f"{resp.status_code}: "
                        f"{resp.text[:200]}"
                    )

            except Exception as exc:
                print(f"[recording] Poll error voor " f"{conversation_id}: {exc}")

            await asyncio.sleep(RECORDING_POLL_INTERVAL)

    # Timeout bereikt
    m = measurements[measurement_index]
    m["recording_latency_sec"] = None
    m["recording_polls"] = polls
    m["recording_available"] = False
    m["recording_status"] = "timeout"
    timeout_sec = polls * RECORDING_POLL_INTERVAL
    m["recording_note"] = f"Recording niet beschikbaar na {timeout_sec}s"
    _save_results()
    print(f"[recording] Timeout voor {conversation_id} " f"na {polls} polls")


def _update_recording_found(
    idx: int,
    recording_latency: float,
    polls: int,
) -> None:
    """Update measurement wanneer recording gevonden is."""
    m = measurements[idx]
    m["recording_latency_sec"] = recording_latency
    m["recording_polls"] = polls
    m["recording_available"] = True
    m["recording_available_at"] = datetime.now(timezone.utc).isoformat()

    trigger = m.get("trigger_latency_sec")
    if trigger is not None:
        total = round(trigger + recording_latency, 2)
        m["total_latency_sec"] = total
        m["total_color"] = _latency_color(total)

    m["recording_color"] = _latency_color(recording_latency)
    _save_results()


# ---------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------
@app.on_event("startup")
async def startup() -> None:
    _load_results()


@app.get("/")
async def root() -> dict[str, Any]:
    return {
        "service": "Genesys Latency Tester",
        "endpoints": {
            "/webhook": "POST — ontvang Genesys events",
            "/results": "GET — JSON metingen + stats",
            "/report": "GET — Markdown rapport",
            "/config": "POST — stel Genesys token in",
            "/health": "GET — health check",
        },
        "measurements_count": len(measurements),
    }


@app.get("/health")
async def health() -> dict[str, Any]:
    return {
        "status": "ok",
        "token_configured": GENESYS_TOKEN is not None,
    }


@app.post("/config")
async def set_config(request: Request) -> dict[str, Any]:
    """Stel runtime configuratie in."""
    global GENESYS_TOKEN
    body = await request.json()
    if "token" in body:
        GENESYS_TOKEN = body["token"]
        preview = str(GENESYS_TOKEN)[:10] + "..."
        return {
            "status": "ok",
            "token_set": True,
            "token_preview": preview,
        }
    return {
        "status": "error",
        "message": "Stuur {'token': '...'} in de body",
    }


@app.post("/webhook")
async def webhook(request: Request) -> JSONResponse:
    """
    Ontvang een Genesys webhook event.
    Log payload, bereken trigger latency, start recording poll.
    """
    received_at = time.time()
    received_dt = datetime.now(timezone.utc)

    try:
        payload: dict[str, Any] = await request.json()
    except Exception:
        body = await request.body()
        payload = {"_raw_body": body.decode("utf-8", errors="replace")}

    print(f"\n{'=' * 60}")
    print(f"[webhook] Event ontvangen om {received_dt.isoformat()}")
    payload_str = json.dumps(payload, indent=2, default=str)
    print(f"[webhook] Payload: {payload_str[:2000]}")
    print(f"{'=' * 60}\n")

    conversation_id = _extract_conversation_id(payload)
    event_timestamp = _parse_event_timestamp(payload)

    trigger_latency: float | None = None
    if event_timestamp:
        trigger_latency = round(received_at - event_timestamp, 2)
        if trigger_latency < 0:
            print(
                f"[webhook] WAARSCHUWING: Negatieve trigger "
                f"latency ({trigger_latency}s)"
            )

    ts_iso = None
    if event_timestamp:
        ts_iso = datetime.fromtimestamp(event_timestamp, tz=timezone.utc).isoformat()

    trigger_color = None
    if trigger_latency is not None and trigger_latency >= 0:
        trigger_color = _latency_color(trigger_latency)

    measurement: dict[str, Any] = {
        "index": len(measurements),
        "conversation_id": conversation_id,
        "received_at": received_dt.isoformat(),
        "event_timestamp_raw": event_timestamp,
        "event_timestamp_iso": ts_iso,
        "trigger_latency_sec": trigger_latency,
        "trigger_color": trigger_color,
        "recording_latency_sec": None,
        "recording_polls": None,
        "recording_available": None,
        "recording_color": None,
        "total_latency_sec": None,
        "total_color": None,
        "raw_payload": payload,
        "headers": dict(request.headers),
    }

    measurements.append(measurement)
    idx = len(measurements) - 1
    _save_results()

    if conversation_id:
        asyncio.create_task(_poll_recording(conversation_id, idx))
        print(f"[webhook] Recording poll gestart " f"voor {conversation_id}")
    else:
        measurement["recording_status"] = "skipped_no_conversation_id"
        measurement["recording_note"] = (
            "Geen conversationId gevonden in payload. " "Check raw_payload in /results."
        )
        _save_results()
        print("[webhook] Geen conversationId gevonden " "— recording poll overgeslagen")

    return JSONResponse(
        content={
            "status": "received",
            "measurement_index": idx,
            "conversation_id": conversation_id,
            "trigger_latency_sec": trigger_latency,
        },
        status_code=200,
    )


def _get_latency_lists() -> tuple[list[float], list[float], list[float]]:
    """Extract trigger, recording en totale latency-lijsten."""
    trigger = [
        m["trigger_latency_sec"]
        for m in measurements
        if m.get("trigger_latency_sec") is not None and m["trigger_latency_sec"] >= 0
    ]
    recording = [
        m["recording_latency_sec"]
        for m in measurements
        if m.get("recording_latency_sec") is not None
    ]
    total = [
        m["total_latency_sec"]
        for m in measurements
        if m.get("total_latency_sec") is not None
    ]
    return trigger, recording, total


@app.get("/results")
async def results() -> dict[str, Any]:
    """JSON overzicht van alle metingen met statistieken."""
    trigger_lat, recording_lat, total_lat = _get_latency_lists()

    return {
        "total_measurements": len(measurements),
        "statistics": {
            "trigger_latency": _compute_stats(trigger_lat),
            "recording_latency": _compute_stats(recording_lat),
            "total_latency": _compute_stats(total_lat),
        },
        "measurements": [
            {k: v for k, v in m.items() if k not in ("raw_payload", "headers")}
            for m in measurements
        ],
    }


@app.get("/report", response_class=PlainTextResponse)
async def report() -> str:
    """Markdown rapport voor Matthe."""
    trig, rec, tot = _get_latency_lists()
    lines: list[str] = []

    lines.append("# Genesys Webhook Latency Test Rapport")
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M")
    lines.append(f"**Datum:** {now_str}")
    lines.append(f"**Totaal metingen:** {len(measurements)}")
    lines.append(f"**Metingen met trigger data:** {len(trig)}")
    lines.append(f"**Metingen met recording data:** {len(rec)}")
    lines.append("")

    _append_beslismatrix(lines)
    _append_stats_sections(lines, trig, rec, tot)
    _append_individual_measurements(lines)
    _append_conclusie(lines, tot)

    lines.append("")
    lines.append("---")
    now_full = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    lines.append(f"*Rapport gegenereerd op {now_full} " f"door Genesys Latency Tester*")

    return "\n".join(lines)


def _append_beslismatrix(lines: list[str]) -> None:
    lines.append("## Beslismatrix")
    lines.append("| Scenario | Gem. Latency | P90 Latency | Actie |")
    lines.append("|----------|-------------|-------------|-------|")
    lines.append("| 🟢 Groen | < 15s | < 30s " "| Polling, direct door |")
    lines.append("| 🟡 Geel | 15-30s | 30-60s " "| Ping acceptabel |")
    lines.append("| 🟠 Oranje | 30-60s | 60-120s " "| Optimalisaties nodig |")
    lines.append("| 🔴 Rood | > 60s | > 120s " "| Streaming nodig |")
    lines.append("")


def _append_stats_sections(
    lines: list[str],
    trig: list[float],
    rec: list[float],
    tot: list[float],
) -> None:
    sections = [
        ("Trigger Latency (event → webhook)", trig),
        ("Recording Latency (webhook → recording)", rec),
        ("Totale Latency (event → recording)", tot),
    ]
    for label, values in sections:
        lines.append(f"## {label}")
        if not values:
            lines.append("*Nog geen data beschikbaar.*")
            lines.append("")
            continue

        stats = _compute_stats(values)
        color = _latency_color(stats["mean"])
        p90c = _latency_color(stats["p90"])

        ce = _color_emoji
        lines.append(
            f"**Beoordeling:** {ce(color)} "
            f"Gemiddeld {color.upper()} | "
            f"{ce(p90c)} P90 {p90c.upper()}"
        )
        lines.append("")
        lines.append("| Metriek | Waarde |")
        lines.append("|---------|--------|")
        lines.append(f"| Aantal metingen | {stats['count']} |")
        lines.append(f"| Gemiddelde | {stats['mean']}s |")
        lines.append(f"| Mediaan | {stats['median']}s |")
        lines.append(f"| Min | {stats['min']}s |")
        lines.append(f"| Max | {stats['max']}s |")
        lines.append(f"| Std. deviatie | {stats['stdev']}s |")
        lines.append(f"| P90 | {stats['p90']}s |")
        lines.append(f"| P95 | {stats['p95']}s |")
        lines.append("")


def _append_individual_measurements(lines: list[str]) -> None:
    lines.append("## Individuele Metingen")
    lines.append("| # | Conv. ID | Trig (s) " "| Rec (s) | Tot (s) | Status | Polls |")
    lines.append("|---|----------|---------- " "|---------|---------|--------|-------|")

    for i, m in enumerate(measurements):
        conv_id = (m.get("conversation_id") or "?")[:12]
        trig = m.get("trigger_latency_sec")
        trig_s = f"{trig}" if trig is not None else "—"
        rec_val = m.get("recording_latency_sec")
        rec_s = f"{rec_val}" if rec_val is not None else "—"
        tot_val = m.get("total_latency_sec")
        tot_s = f"{tot_val}" if tot_val is not None else "—"
        emoji = _color_emoji(m["total_color"]) if m.get("total_color") else "⏳"
        polls = m.get("recording_polls") or "—"
        rec_status = m.get("recording_status", "")
        if m.get("recording_available"):
            status = f"{emoji} OK"
        elif rec_status:
            status = rec_status
        else:
            status = "⏳ polling..."

        lines.append(
            f"| {i + 1} | `{conv_id}` "
            f"| {trig_s} | {rec_s} | {tot_s} "
            f"| {status} | {polls} |"
        )


def _append_conclusie(
    lines: list[str],
    total_latencies: list[float],
) -> None:
    if not total_latencies:
        lines.append("## Conclusie")
        lines.append("*Onvoldoende data. Minimaal 15 metingen nodig.*")
        return

    mean_t = round(statistics.mean(total_latencies), 2)
    sv = sorted(total_latencies)
    n = len(sv)
    p90_t = round(sv[int(n * 0.9)] if n >= 2 else sv[-1], 2)
    oc = _latency_color(mean_t)
    p90c = _latency_color(p90_t)
    ce = _color_emoji

    lines.append("## Conclusie & Aanbeveling")
    lines.append(
        f"- **Gem. totale latency:** {mean_t}s " f"→ {ce(oc)} **{oc.upper()}**"
    )
    lines.append(
        f"- **P90 totale latency:** {p90_t}s " f"→ {ce(p90c)} **{p90c.upper()}**"
    )

    advice = {
        "groen": (
            "Polling architectuur is geschikt. " "Direct doorgaan met implementatie."
        ),
        "geel": ("Latencies zijn acceptabel. " "Polling met retry-logica volstaat."),
        "oranje": ("Latencies zijn hoog. " "Overweeg optimalisaties of streaming."),
        "rood": ("Streaming architectuur nodig. " "Polling is niet snel genoeg."),
    }
    lines.append(f"- **Aanbeveling:** {advice[oc]}")


@app.get("/report/html", response_class=HTMLResponse)
async def report_html() -> str:
    """HTML versie van het rapport."""
    md = await report()

    css = (
        "body{font-family:system-ui,sans-serif;"
        "max-width:900px;margin:40px auto;"
        "padding:0 20px;color:#1a1a1a}"
        "table{border-collapse:collapse;"
        "width:100%;margin:16px 0}"
        "th,td{border:1px solid #ddd;"
        "padding:8px 12px;text-align:left}"
        "th{background:#f5f5f5;font-weight:600}"
        "code{background:#f0f0f0;padding:2px 6px;"
        "border-radius:3px;font-size:0.9em}"
        "h1{border-bottom:2px solid #333;"
        "padding-bottom:8px}"
        "h2{margin-top:32px;color:#333}"
    )

    html = ["<!DOCTYPE html><html><head>"]
    html.append('<meta charset="utf-8">')
    html.append("<title>Genesys Latency Rapport</title>")
    html.append(f"<style>{css}</style>")
    html.append("</head><body>")

    in_table = False
    for line in md.split("\n"):
        if line.startswith("# "):
            html.append(f"<h1>{line[2:]}</h1>")
        elif line.startswith("## "):
            if in_table:
                html.append("</table>")
                in_table = False
            html.append(f"<h2>{line[3:]}</h2>")
        elif line.startswith("|") and "---" in line:
            continue
        elif line.startswith("|"):
            cells = [c.strip() for c in line.split("|")[1:-1]]
            if not in_table:
                html.append("<table>")
                in_table = True
                ths = "".join(f"<th>{c}</th>" for c in cells)
                html.append(f"<tr>{ths}</tr>")
            else:
                tds = "".join(f"<td>{c}</td>" for c in cells)
                html.append(f"<tr>{tds}</tr>")
        elif line.startswith("**"):
            clean = line.replace("**", "")
            html.append(f"<p><strong>{clean}</strong></p>")
        elif line.startswith("- "):
            html.append(f"<p style='margin-left:16px'>" f"{line[2:]}</p>")
        elif line.startswith("*") and line.endswith("*"):
            html.append(f"<p><em>{line.strip('*')}</em></p>")
        elif line.strip() == "---":
            if in_table:
                html.append("</table>")
                in_table = False
            html.append("<hr>")
        elif line.strip():
            html.append(f"<p>{line}</p>")

    if in_table:
        html.append("</table>")
    html.append("</body></html>")

    return "\n".join(html)


# ---------------------------------------------------------------
# Entrypoint
# ---------------------------------------------------------------
if __name__ == "__main__":
    import os

    import uvicorn

    port = int(os.environ.get("PORT", "8000"))

    print("\n" + "=" * 60)
    print("  GENESYS WEBHOOK LATENCY TEST SERVER")
    print("=" * 60)
    print(f"  Port: {port}")
    print(f"  Resultaten: {RESULTS_FILE}")
    print("  Endpoints:")
    print("    POST /webhook     — ontvang events")
    print("    GET  /results     — JSON metingen + stats")
    print("    GET  /report      — Markdown rapport")
    print("    GET  /report/html — HTML rapport")
    print("    POST /config      — stel token in")
    print("    GET  /health      — health check")
    print("=" * 60 + "\n")

    uvicorn.run(app, host="0.0.0.0", port=port)
