#!/usr/bin/env python3
"""
TiquiRifas CR — Plataforma de Sorteos & Rifas Digitales con SINPE Móvil y JPS
AuraFlow Tech Ops - 2026
"""

import os
import sys
import time
import json
import sqlite3
import hashlib
import urllib.request
import urllib.parse
from datetime import datetime, timedelta
from typing import List, Optional
from pydantic import BaseModel
from fastapi import FastAPI, HTTPException, Request, Depends, Header
from fastapi.responses import HTMLResponse, JSONResponse, FileResponse
from fastapi.staticfiles import StaticFiles
from fastapi.middleware.cors import CORSMiddleware

DB_PATH = os.path.join(os.path.dirname(__file__), "data", "rifas.db")
STATIC_DIR = os.path.join(os.path.dirname(__file__), "static")
ADMIN_PIN = "1410"

# Botón WhatsApp de notificación / bridge
WABOT_URL = os.getenv("WABOT_URL", "http://127.0.0.1:8001/send")
TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
TELEGRAM_CHAT_ID = os.getenv("OWNER_CHAT_ID", "8934877782")

app = FastAPI(title="TiquiRifas CR API", version="1.0.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

def get_db():
    conn = sqlite3.connect(DB_PATH, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return conn

def init_db():
    os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
    conn = get_db()
    c = conn.cursor()

    c.execute("""
    CREATE TABLE IF NOT EXISTS raffles (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        title TEXT NOT NULL,
        description TEXT,
        prize_name TEXT NOT NULL,
        prize_image TEXT,
        prize_value_crc INTEGER NOT NULL,
        ticket_price_crc INTEGER NOT NULL,
        total_tickets INTEGER NOT NULL DEFAULT 100,
        jps_draw_type TEXT NOT NULL DEFAULT 'Chances / Lotería JPS (Primer Premio)',
        draw_date TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'active',
        winning_number TEXT,
        winner_name TEXT,
        winner_ticket_code TEXT,
        created_at TEXT NOT NULL
    );
    """)

    c.execute("""
    CREATE TABLE IF NOT EXISTS tickets (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        raffle_id INTEGER NOT NULL,
        number TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'available',
        buyer_name TEXT,
        buyer_phone TEXT,
        buyer_cedula TEXT,
        sinpe_reference TEXT,
        ticket_code TEXT UNIQUE,
        reserved_at TEXT,
        sold_at TEXT,
        FOREIGN KEY (raffle_id) REFERENCES raffles(id)
    );
    """)

    c.execute("""
    CREATE TABLE IF NOT EXISTS settings (
        key TEXT PRIMARY KEY,
        value TEXT
    );
    """)

    # Configs default
    c.execute("INSERT OR IGNORE INTO settings (key, value) VALUES ('sinpe_number', '+506 8941-8680')")
    c.execute("INSERT OR IGNORE INTO settings (key, value) VALUES ('sinpe_name', 'Santiago Delgado L.')")
    c.execute("INSERT OR IGNORE INTO settings (key, value) VALUES ('sinpe_bank', 'BAC Credomatic / Banco Nacional')")

    # Seed first raffle if none
    c.execute("SELECT COUNT(*) as cnt FROM raffles")
    if c.fetchone()["cnt"] == 0:
        c.execute("""
        INSERT INTO raffles (
            title, description, prize_name, prize_image, prize_value_crc, ticket_price_crc,
            total_tickets, jps_draw_type, draw_date, status, created_at
        ) VALUES (
            'Gran Sorteo Digital JPS: Moto Yamaha Ray ZR 125cc o ₡1,000,000 en Efectivo',
            'Sorteo 100% legal y transparente. Juega en estricta combinación con el Primer Premio del sorteo de Chances / Lotería Nacional de la Junta de Protección Social (JPS). Solo 100 números (del 00 al 99).',
            'Yamaha Ray ZR 125cc 0km / ₡1,000,000 SINPE',
            'https://images.unsplash.com/photo-1558981403-c5f9899a28bc?auto=format&fit=crop&w=800&q=80',
            1000000,
            10000,
            100,
            'Chances JPS (Primer Premio)',
            'Próximo Sorteo JPS',
            'active',
            datetime('now')
        );
        """)
        raffle_id = c.lastrowid
        for i in range(100):
            num_str = f"{i:02d}"
            c.execute("INSERT INTO tickets (raffle_id, number, status) VALUES (?, ?, 'available')", (raffle_id, num_str))

    conn.commit()
    conn.close()

init_db()

def send_telegram_alert(msg: str):
    url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"
    payload = urllib.parse.urlencode({
        "chat_id": TELEGRAM_CHAT_ID,
        "text": f"🎟️ <b>[TiquiRifas JPS]</b> {msg}",
        "parse_mode": "HTML"
    }).encode("utf-8")
    try:
        req = urllib.request.Request(url, data=payload)
        with urllib.request.urlopen(req, timeout=5):
            pass
    except Exception:
        pass

# Models
class ReserveRequest(BaseModel):
    raffle_id: int
    numbers: List[str]
    buyer_name: str
    buyer_phone: str
    buyer_cedula: Optional[str] = ""
    sinpe_reference: Optional[str] = ""

class ConfirmSinpeRequest(BaseModel):
    raffle_id: int
    numbers: List[str]
    buyer_phone: str
    sinpe_reference: str

class ApproveTicketRequest(BaseModel):
    ticket_id: int
    admin_pin: str

class DeclareWinnerRequest(BaseModel):
    raffle_id: int
    winning_number: str
    admin_pin: str

# API Routes
@app.get("/api/raffle")
def get_active_raffle():
    conn = get_db()
    c = conn.cursor()
    c.execute("SELECT * FROM raffles WHERE status = 'active' ORDER BY id DESC LIMIT 1")
    raffle = c.fetchone()
    if not raffle:
        conn.close()
        return JSONResponse({"ok": False, "error": "No hay sorteo activo"}, status_code=404)

    raffle_dict = dict(raffle)
    
    # Clean expired reservations (older than 20 mins)
    c.execute("""
    UPDATE tickets 
    SET status = 'available', buyer_name = NULL, buyer_phone = NULL, reserved_at = NULL 
    WHERE raffle_id = ? AND status = 'reserved' AND reserved_at < datetime('now', '-20 minutes')
    """, (raffle_dict["id"],))
    conn.commit()

    # Get tickets
    c.execute("SELECT id, number, status, buyer_name, ticket_code FROM tickets WHERE raffle_id = ? ORDER BY CAST(number AS INTEGER) ASC", (raffle_dict["id"],))
    tickets = []
    sold_count = 0
    reserved_count = 0

    for r in c.fetchall():
        t = dict(r)
        if t["status"] == "sold":
            sold_count += 1
            # Mask buyer name for public view
            if t["buyer_name"]:
                parts = t["buyer_name"].split()
                t["buyer_name"] = f"{parts[0]} {parts[1][0]}***" if len(parts) > 1 else f"{parts[0][:3]}***"
        elif t["status"] in ("reserved", "pending_sinpe"):
            reserved_count += 1
            t["buyer_name"] = "En proceso de pago"
        tickets.append(t)

    # Settings
    c.execute("SELECT key, value FROM settings")
    settings = {r["key"]: r["value"] for r in c.fetchall()}
    conn.close()

    total = raffle_dict["total_tickets"]
    available_count = total - sold_count - reserved_count
    collected_crc = sold_count * raffle_dict["ticket_price_crc"]

    return {
        "ok": True,
        "raffle": raffle_dict,
        "tickets": tickets,
        "stats": {
            "total": total,
            "sold": sold_count,
            "reserved": reserved_count,
            "available": available_count,
            "percent_sold": round((sold_count / total) * 100, 1),
            "collected_crc": collected_crc,
            "prize_crc": raffle_dict["prize_value_crc"]
        },
        "settings": settings
    }

@app.post("/api/reserve")
def reserve_tickets(req: ReserveRequest):
    if not req.numbers:
        raise HTTPException(status_code=400, detail="Debes seleccionar al menos un número.")
    
    conn = get_db()
    c = conn.cursor()
    
    # Check availability
    placeholders = ",".join("?" * len(req.numbers))
    c.execute(f"SELECT number, status FROM tickets WHERE raffle_id = ? AND number IN ({placeholders})", [req.raffle_id] + req.numbers)
    rows = c.fetchall()
    
    for r in rows:
        if r["status"] == "sold":
            conn.close()
            raise HTTPException(status_code=400, detail=f"El número {r['number']} ya fue vendido.")
        if r["status"] in ("reserved", "pending_sinpe") and r["number"] not in req.numbers:
            conn.close()
            raise HTTPException(status_code=400, detail=f"El número {r['number']} está reservado temporalmente.")

    now_iso = datetime.now().isoformat()
    # Mark as reserved or pending_sinpe
    status = "pending_sinpe" if req.sinpe_reference else "reserved"
    for num in req.numbers:
        token = hashlib.sha256(f"{req.raffle_id}-{num}-{req.buyer_phone}-{time.time()}".encode()).hexdigest()[:10].upper()
        c.execute("""
        UPDATE tickets 
        SET status = ?, buyer_name = ?, buyer_phone = ?, buyer_cedula = ?, sinpe_reference = ?, ticket_code = ?, reserved_at = ?
        WHERE raffle_id = ? AND number = ?
        """, (status, req.buyer_name, req.buyer_phone, req.buyer_cedula, req.sinpe_reference, token, now_iso, req.raffle_id, num))

    conn.commit()
    conn.close()

    # Notify Telegram Ops
    nums_str = ", ".join(req.numbers)
    send_telegram_alert(
        f"<b>¡Nueva Reserva de Boletos!</b>\n"
        f"👤 <b>Cliente:</b> {req.buyer_name} ({req.buyer_phone})\n"
        f"🔢 <b>Números:</b> [{nums_str}]\n"
        f"💵 <b>Comprobante SINPE:</b> {req.sinpe_reference or 'Pendiente de enviar'}"
    )

    return {
        "ok": True,
        "message": f"Números {nums_str} reservados con éxito.",
        "numbers": req.numbers,
        "expires_in_minutes": 20
    }

@app.get("/api/ticket/{code}")
def get_ticket(code: str):
    conn = get_db()
    c = conn.cursor()
    c.execute("""
    SELECT t.*, r.title, r.prize_name, r.draw_date, r.jps_draw_type, r.ticket_price_crc, r.status as raffle_status, r.winning_number
    FROM tickets t
    JOIN raffles r ON t.raffle_id = r.id
    WHERE t.ticket_code = ?
    """, (code,))
    ticket = c.fetchone()
    conn.close()

    if not ticket:
        raise HTTPException(status_code=404, detail="Boleto no encontrado")

    td = dict(ticket)
    return {"ok": True, "ticket": td}

# Admin endpoints
@app.get("/api/admin/tickets")
def admin_get_tickets(pin: str, raffle_id: Optional[int] = 1):
    if pin != ADMIN_PIN:
        raise HTTPException(status_code=403, detail="PIN Administrativo Incorrecto")
    conn = get_db()
    c = conn.cursor()
    c.execute("SELECT * FROM tickets WHERE raffle_id = ? ORDER BY CAST(number AS INTEGER) ASC", (raffle_id,))
    tickets = [dict(r) for r in c.fetchall()]
    conn.close()
    return {"ok": True, "tickets": tickets}

@app.post("/api/admin/ticket/approve")
def admin_approve_ticket(req: ApproveTicketRequest):
    if req.admin_pin != ADMIN_PIN:
        raise HTTPException(status_code=403, detail="PIN Incorrecto")
    conn = get_db()
    c = conn.cursor()
    c.execute("SELECT * FROM tickets WHERE id = ?", (req.ticket_id,))
    t = c.fetchone()
    if not t:
        conn.close()
        raise HTTPException(status_code=404, detail="Boleto no existe")

    now_iso = datetime.now().isoformat()
    ticket_code = t["ticket_code"] or hashlib.sha256(f"{t['raffle_id']}-{t['number']}-{time.time()}".encode()).hexdigest()[:10].upper()
    c.execute("UPDATE tickets SET status = 'sold', ticket_code = ?, sold_at = ? WHERE id = ?", (ticket_code, now_iso, req.ticket_id))
    conn.commit()
    conn.close()

    send_telegram_alert(f"✅ <b>Pago Confirmado:</b> Boleto <b>#{t['number']}</b> vendido a {t['buyer_name']} ({t['buyer_phone']}). Código: {ticket_code}")

    return {"ok": True, "message": f"Boleto #{t['number']} marcado como VENDIDO.", "ticket_code": ticket_code}

@app.post("/api/admin/ticket/release")
def admin_release_ticket(req: ApproveTicketRequest):
    if req.admin_pin != ADMIN_PIN:
        raise HTTPException(status_code=403, detail="PIN Incorrecto")
    conn = get_db()
    c = conn.cursor()
    c.execute("UPDATE tickets SET status = 'available', buyer_name = NULL, buyer_phone = NULL, buyer_cedula = NULL, sinpe_reference = NULL, ticket_code = NULL, reserved_at = NULL, sold_at = NULL WHERE id = ?", (req.ticket_id,))
    conn.commit()
    conn.close()
    return {"ok": True, "message": "Boleto liberado a disponible."}

@app.post("/api/admin/draw/declare-winner")
def declare_winner(req: DeclareWinnerRequest):
    if req.admin_pin != ADMIN_PIN:
        raise HTTPException(status_code=403, detail="PIN Incorrecto")
    
    conn = get_db()
    c = conn.cursor()
    c.execute("SELECT * FROM tickets WHERE raffle_id = ? AND number = ?", (req.raffle_id, req.winning_number))
    winning_ticket = c.fetchone()

    winner_name = winning_ticket["buyer_name"] if winning_ticket and winning_ticket["status"] == "sold" else "Sin ganador registrado (Boleto no vendido)"
    ticket_code = winning_ticket["ticket_code"] if winning_ticket else ""

    c.execute("""
    UPDATE raffles 
    SET status = 'finished', winning_number = ?, winner_name = ?, winner_ticket_code = ?
    WHERE id = ?
    """, (req.winning_number, winner_name, ticket_code, req.raffle_id))

    conn.commit()
    conn.close()

    send_telegram_alert(f"🏆 <b>¡GANADOR OFICIAL JPS PROCLAMADO!</b>\nNúmero Ganador JPS: <b>{req.winning_number}</b>\nGanador: <b>{winner_name}</b>\nBoleto: {ticket_code}")

    return {
        "ok": True,
        "winning_number": req.winning_number,
        "winner_name": winner_name,
        "ticket_code": ticket_code
    }

# Mount static files
if os.path.exists(STATIC_DIR):
    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

@app.get("/")
def serve_home():
    index_path = os.path.join(STATIC_DIR, "index.html")
    if os.path.exists(index_path):
        return FileResponse(index_path)
    return HTMLResponse("<h1>TiquiRifas CR en preparación</h1>")

if __name__ == "__main__":
    import uvicorn
    uvicorn.run("server:app", host="0.0.0.0", port=3070, reload=False)
