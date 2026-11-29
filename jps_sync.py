#!/usr/bin/env python3
"""
JPS Results Sync Daemon / CLI
Monitors or updates official JPS results for TiquiRifas CR
"""

import sys
import sqlite3
import urllib.request
import json
import re

DB_PATH = "/root/tiquirifas-platform/data/rifas.db"

def set_winning_number(raffle_id: int, winning_number: str):
    num_str = f"{int(winning_number):02d}"
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    c = conn.cursor()

    c.execute("SELECT * FROM tickets WHERE raffle_id = ? AND number = ?", (raffle_id, num_str))
    ticket = c.fetchone()

    winner_name = ticket["buyer_name"] if ticket and ticket["status"] == "sold" else "Sin ganador registrado (Boleto no vendido)"
    ticket_code = ticket["ticket_code"] if ticket else ""

    c.execute("""
    UPDATE raffles 
    SET status = 'finished', winning_number = ?, winner_name = ?, winner_ticket_code = ?
    WHERE id = ?
    """, (num_str, winner_name, ticket_code, raffle_id))

    conn.commit()
    conn.close()
    print(f"✅ Sorteo #{raffle_id} finalizado: Número ganador JPS #{num_str} | Ganador: {winner_name}")

if __name__ == "__main__":
    if len(sys.argv) >= 3:
        raffle_id = int(sys.argv[1])
        win_num = sys.argv[2]
        set_winning_number(raffle_id, win_num)
    else:
        print("Uso: python3 jps_sync.py <raffle_id> <winning_number>")
