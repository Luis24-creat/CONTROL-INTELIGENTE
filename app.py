#!/usr/bin/env python3
# app.py - Servidor Flask mejorado para control de luces con parser inteligente

import os
import time
import json
import re
from flask import Flask, request, jsonify, send_from_directory
# Para matching tolerante
from difflib import get_close_matches
import random  # <-- AGREGA ESTA LÍNEA

# Intentar importar google-genai (opcional)
try:
    from google import genai
    from google.genai import types
except Exception:
    genai = None
    types = None

# pyserial (opcional si quieres comunicar con Arduino)
try:
    import serial
    from serial.tools import list_ports
except Exception:
    serial = None
    list_ports = None

# Para matching tolerante
from difflib import get_close_matches

# ----------------------- Configuración -----------------------
APP_PORT = int(os.getenv("APP_PORT", "5000"))
SERIAL_BAUD = int(os.getenv("SERIAL_BAUD", "115200"))
SERIAL_PORT = os.getenv("SERIAL_PORT", "")
IA_MODEL = os.getenv("IA_MODEL", "gemini-2.5-flash")
GEMINI_API_KEY = "AIzaSyCKEUm02xaQMdPNa-f8lYFJwOlmuBG_08I"

# Contadores para estadísticas
stats = {
    "parser_rules": 0,
    "gemini_api": 0,
    "failed": 0
}

# Lista de habitaciones/luces soportadas
ROOMS = {
    "SALA": ["sala", "living", "sala de estar"],
    "CUARTO": ["cuarto", "dormitorio", "habitación", "habitacion"],
    "BANIO": ["baño", "banio", "bano"],
    "COCINA": ["cocina"],
    "PATIO": ["patio", "exterior", "terraza"]
}

# Genera un mapa inverso de sinónimos -> ROOM
SYNONYM_TO_ROOM = {}
for key, synonyms in ROOMS.items():
    for s in synonyms:
        SYNONYM_TO_ROOM[s.lower()] = key

# Lista de sinónimos plana (para fuzzy matching)
ALL_SYNONYMS = list(SYNONYM_TO_ROOM.keys())
# ----------------------- RESPUESTAS HUMANIZADAS -----------------------
RESPUESTAS_HUMANIZADAS = {
    "encender_una": [
        "Entendido, {rooms} encendida",
        "Listo, {rooms} está encendida",
        "Hecho, {rooms} encendida",
        "Perfecto, {rooms} ya tiene luz",
        "Claro, {rooms} encendida"
    ],
    "encender_varias": [
        "Entendido, {rooms} encendidas",
        "Listo, he encendido {rooms}",
        "Perfecto, {rooms} ya están encendidas",
        "Hecho, {rooms} encendidas",
        "Claro, {rooms} ahora tienen luz"
    ],
    "apagar_una": [
        "Entendido, {rooms} apagada",
        "Listo, {rooms} está apagada",
        "Hecho, {rooms} apagada",
        "Perfecto, {rooms} sin luz",
        "Claro, {rooms} apagada"
    ],
    "apagar_varias": [
        "Entendido, {rooms} apagadas",
        "Listo, he apagado {rooms}",
        "Perfecto, {rooms} ya están apagadas",
        "Hecho, {rooms} apagadas",
        "Claro, {rooms} sin luz ahora"
    ],
    "encender_todas": [
        "Entendido, todas las luces encendidas",
        "Listo, he encendido todas las luces",
        "Perfecto, toda la casa iluminada",
        "Hecho, todas las luces están encendidas",
        "Claro, todas las luces activadas"
    ],
    "apagar_todas": [
        "Entendido, todas las luces apagadas",
        "Listo, he apagado todas las luces",
        "Perfecto, todas las luces están apagadas",
        "Hecho, todo apagado",
        "Claro, todas las luces desactivadas"
    ],
    "mixto": [
        "Entendido, cambios realizados",
        "Listo, he ajustado las luces",
        "Perfecto, configuración aplicada",
        "Hecho, luces ajustadas",
        "Claro, cambios completados"
    ],
    "error": [
        "Disculpe, no he entendido el comando",
        "Perdón, ¿podría repetir la instrucción?",
        "No he comprendido, intente de nuevo",
        "Lo siento, no he captado el comando",
        "Disculpe, no he procesado esa instrucción"
    ]
}

def generar_respuesta_humana(actions):
    """Genera una respuesta más humana y natural basada en las acciones."""
    if not actions:
        return random.choice(RESPUESTAS_HUMANIZADAS["error"])
    
    on_rooms = [r.lower() for r, s in actions if s == "ON"]
    off_rooms = [r.lower() for r, s in actions if s == "OFF"]
    
    # Todas encendidas
    if len(on_rooms) == 5 and not off_rooms:
        return random.choice(RESPUESTAS_HUMANIZADAS["encender_todas"])
    
    # Todas apagadas
    if len(off_rooms) == 5 and not on_rooms:
        return random.choice(RESPUESTAS_HUMANIZADAS["apagar_todas"])
    
    # Mixto
    if on_rooms and off_rooms:
        return random.choice(RESPUESTAS_HUMANIZADAS["mixto"])
    
    # Solo encender
    if on_rooms:
        rooms_text = ", ".join(on_rooms[:-1]) + (" y " if len(on_rooms) > 1 else "") + on_rooms[-1]
        if len(on_rooms) == 1:
            return random.choice(RESPUESTAS_HUMANIZADAS["encender_una"]).format(rooms=rooms_text)
        else:
            return random.choice(RESPUESTAS_HUMANIZADAS["encender_varias"]).format(rooms=rooms_text)
    
    # Solo apagar
    if off_rooms:
        rooms_text = ", ".join(off_rooms[:-1]) + (" y " if len(off_rooms) > 1 else "") + off_rooms[-1]
        if len(off_rooms) == 1:
            return random.choice(RESPUESTAS_HUMANIZADAS["apagar_una"]).format(rooms=rooms_text)
        else:
            return random.choice(RESPUESTAS_HUMANIZADAS["apagar_varias"]).format(rooms=rooms_text)
    
    return random.choice(RESPUESTAS_HUMANIZADAS["mixto"])
# ----------------------- Inicializar cliente IA -----------------------
client = None
if genai and GEMINI_API_KEY:
    try:
        client = genai.Client(api_key=GEMINI_API_KEY)
        print("[INFO] Cliente de Gemini inicializado.")
    except Exception as e:
        client = None
        print("[WARN] No se pudo inicializar cliente Gemini:", e)
else:
    print("[WARN] google-genai no disponible o sin API key.")

# ----------------------- Serial helpers -----------------------
serial_conn = None

def find_serial_port():
    if SERIAL_PORT:
        return SERIAL_PORT
    if list_ports is None:
        return None
    candidates = [p.device for p in list_ports.comports()]
    common_order = ["COM3","COM4","COM5","/dev/ttyACM0","/dev/ttyUSB0","/dev/ttyUSB1","/dev/ttyACM1"]
    for c in common_order:
        if c in candidates:
            return c
    return candidates[0] if candidates else None

def open_serial():
    global serial_conn
    port = find_serial_port()
    if port is None or serial is None:
        print("[WARN] Serial no disponible.")
        return False
    try:
        if serial_conn and getattr(serial_conn, "is_open", False):
            return True
        serial_conn = serial.Serial(port, SERIAL_BAUD, timeout=1)
        time.sleep(1.2)
        print(f"[INFO] Conectado a serial: {port} @ {SERIAL_BAUD}")
        return True
    except Exception as e:
        serial_conn = None
        print("[WARN] No se pudo abrir serial:", e)
        return False

_opened = open_serial()

def send_cmd_to_arduino(cmd):
    global serial_conn
    if serial is None:
        return {"ok": False, "error": "pyserial no instalado."}
    if not (serial_conn and getattr(serial_conn, "is_open", False)):
        if not open_serial():
            return {"ok": False, "error": f"Sin conexión serial"}
    try:
        serial_conn.write((cmd.strip() + "\n").encode("utf-8"))
        time.sleep(0.05)
        resp = ""
        timeout = time.time() + 0.5
        while time.time() < timeout:
            if serial_conn.in_waiting:
                line = serial_conn.readline().decode('utf-8', errors='ignore').strip()
                if line:
                    resp += line + "\n"
            else:
                time.sleep(0.02)
        return {"ok": True, "resp": resp}
    except Exception as e:
        try:
            serial_conn.close()
        except Exception:
            pass
        serial_conn = None
        return {"ok": False, "error": f"Error serial: {e}"}

# ----------------------- Parser por Reglas Mejorado -----------------------
def normalize_text(text):
    """Normaliza texto para procesamiento"""
    text = text.lower()
    # Normalizar acentos y ñ
    text = text.replace('á', 'a').replace('é', 'e').replace('í', 'i')
    text = text.replace('ó', 'o').replace('ú', 'u').replace('ñ', 'n')
    return text

def tokenize_for_ngrams(text):
    # simple tokenización por espacios, quitamos caracteres no alfanuméricos salvo espacios
    txt = re.sub(r'[^a-z0-9\s]', ' ', text.lower())
    tokens = [t for t in txt.split() if t]
    return tokens

def candidate_ngrams(tokens, max_n=3):
    ngrams = []
    n = len(tokens)
    for size in range(1, max_n+1):
        for i in range(0, n-size+1):
            ngram = " ".join(tokens[i:i+size])
            ngrams.append(ngram)
    return ngrams

def find_rooms_in_text(text):
    """
    Encuentra habitaciones mencionadas en el texto.
    Hace:
      - búsqueda exacta de sinónimos
      - si no encuentra, búsqueda tolerante por aproximación (fuzzy) en n-grams
    Devuelve lista de claves de ROOM (mayúsculas) sin duplicados.
    """
    text_norm = normalize_text(text)
    found = []
    # búsqueda exacta (contiene)
    for syn, room_key in SYNONYM_TO_ROOM.items():
        if syn in text_norm:
            if room_key not in found:
                found.append(room_key)

    # Si no hay encontrados o por si faltan, usar fuzzy en n-grams
    tokens = tokenize_for_ngrams(text_norm)
    ngrams = candidate_ngrams(tokens, max_n=3)
    # para evitar matches triviales, filtramos ngrams de 1-3 palabras
    for ng in ngrams:
        # evita matches muy cortos (1 char)
        if len(ng) < 2:
            continue
        # buscar coincidencias parecidas en la lista de sinónimos
        matches = get_close_matches(ng, ALL_SYNONYMS, n=1, cutoff=0.75)
        if matches:
            syn = matches[0]
            room_key = SYNONYM_TO_ROOM.get(syn)
            if room_key and room_key not in found:
                found.append(room_key)

    return found

def _process_clause_actions(clause_text, current_state):
    """
    Procesa una cláusula (ej: 'enciende todas menos la cocina') y actualiza current_state (dict room->'ON'/'OFF'/None)
    current_state es modificado in-place y también se devuelve.
    """
    text_norm = normalize_text(clause_text)

    # detectores básicos
    has_on = any(k in text_norm for k in ['enciende', 'encienda', 'encender', 'prende', 'prender', 'activa', 'activar', 'on'])
    has_off = any(k in text_norm for k in ['apaga', 'apague', 'apagar', 'desactiva', 'desactivar', 'off'])
    # palabras que indican "todas"
    has_todas = any(k in text_norm for k in ['todas', 'todos', 'todo', 'las luces', 'las luces', 'las'])
    # palabras que indican "menos" / "excepto"
    has_menos = any(k in text_norm for k in ['menos', 'excepto', 'salvo'])

    # habitaciones mencionadas en la cláusula (posibles objetivos o exclusiones)
    rooms_in_clause = find_rooms_in_text(clause_text)

    # Priorizar casos
    # 1) "enciende/apaga todas menos X" -> set all to ON/OFF then flip exclusions
    if has_todas and has_menos and rooms_in_clause:
        if has_on and not has_off:
            # enciende todas menos X => X OFF, resto ON
            for r in ROOMS.keys():
                current_state[r] = "ON"
            for r in rooms_in_clause:
                current_state[r] = "OFF"
            return current_state
        if has_off and not has_on:
            # apaga todas menos X => X ON, resto OFF
            for r in ROOMS.keys():
                current_state[r] = "OFF"
            for r in rooms_in_clause:
                current_state[r] = "ON"
            return current_state
        # si ambos existen en la cláusula, dejamos que el flujo principal lo gestione (caerá a abajo)

    # 2) "enciende/apaga todas" sin 'menos'
    if has_todas and not has_menos and not rooms_in_clause:
        if has_on and not has_off:
            for r in ROOMS.keys():
                current_state[r] = "ON"
            return current_state
        if has_off and not has_on:
            for r in ROOMS.keys():
                current_state[r] = "OFF"
            return current_state

    # 3) cláusula contiene habitaciones específicas (ej: "enciende la cocina y la sala")
    if rooms_in_clause and not has_menos:
        if has_on and not has_off:
            for r in rooms_in_clause:
                current_state[r] = "ON"
            return current_state
        if has_off and not has_on:
            for r in rooms_in_clause:
                current_state[r] = "OFF"
            return current_state

    # 4) cláusula con 'menos' pero sin 'todas' explícita -> interpretar como opuesto
    # ej: "enciende la sala menos la cocina" (raro, pero manejable)
    if has_menos and rooms_in_clause:
        # si la cláusula tiene 'enciende' y menciona un grupo (por ejemplo 'enciende la sala menos la cocina'),
        # asumimos que la intención es: enciende lo mencionado, apaga lo excluido.
        if has_on and not has_off:
            for r in rooms_in_clause:
                current_state[r] = "ON"
            # intentar encontrar las exclusiones (frases tras menos)
            # ya asignamos exclusiones en rooms_in_clause por simpleza: si aparece 'menos la cocina', cocina está en rooms_in_clause
            # no hacemos cambios adicionales aquí
            return current_state
        if has_off and not has_on:
            for r in rooms_in_clause:
                current_state[r] = "OFF"
            return current_state

    # 5) cláusulas simples con both words - interpretamos por proximidad (verbos y objetos)
    if has_on and has_off:
        # Intentaremos inferir por proximidad: si hay 'menos' / 'excepto' cerca de 'enciende', ligamos esa parte a encender.
        # Simplificamos: si la cláusula contiene "menos" y aparece después de 'enciende', lo interpretamos como "enciende X y apaga demás"
        pos_on = min([text_norm.find(k) for k in ['enciende','encienda','encender','prende','prender','activa','activar'] if text_norm.find(k) >= 0] + [9999])
        pos_off = min([text_norm.find(k) for k in ['apaga','apague','apagar','desactiva','desactivar'] if text_norm.find(k) >= 0] + [9999])

        if pos_on < pos_off:
            # "enciende X y apaga Y" -> si se reconocen rooms_in_clause asumimos que son las que se encienden
            if rooms_in_clause:
                # enciende las mencionadas, apaga las demás
                for r in ROOMS.keys():
                    current_state[r] = "OFF"
                for r in rooms_in_clause:
                    current_state[r] = "ON"
                return current_state
        else:
            # "apaga X y enciende Y" -> si se reconocen rooms_in_clause asumimos que son las que se apagan
            if rooms_in_clause:
                for r in ROOMS.keys():
                    current_state[r] = "ON"
                for r in rooms_in_clause:
                    current_state[r] = "OFF"
                return current_state

    # 6) Si no se pudo interpretar, no cambiar estado desde aquí
    return current_state

def parse_smart_command(text):
    """
    Parser inteligente de comandos con todas las variantes.
    Ahora:
      - divide el texto en cláusulas (por comas, 'y', 'pero', 'entonces', puntos)
      - procesa cada cláusula en orden, aplicando acciones y permitiendo que cláusulas posteriores sobreescriban
      - devuelve acciones para ejecutar (solo habitaciones cuya acción final sea ON/OFF)
    """
    text_norm = normalize_text(text)

    # dividir en cláusulas (tratamos conjunciones comunes)
    # conservamos el texto original de cada cláusula para mejor matching de habitaciones
    clauses = re.split(r'[.,;]\s*|\s+\bpero\b\s+|\s+\by\b\s+|\s+\bthen\b\s+|\s+\bentonces\b\s+|\s+\bluego\b\s+', text, flags=re.IGNORECASE)
    # estado temporal por habitación: None = sin cambio, "ON"/"OFF" = acción deseada
    current_state = {r: None for r in ROOMS.keys()}

    for clause in clauses:
        clause = clause.strip()
        if not clause:
            continue
        # procesar cláusula y actualizar current_state
        current_state = _process_clause_actions(clause, current_state)

    # construir lista de acciones finales (solo las habitaciones con estado no None)
    actions = []
    for r, state in current_state.items():
        if state in ("ON", "OFF"):
            actions.append((r, state))

    if not actions:
        return None

    # generar mensaje hablable
    on_rooms = [r for r, s in actions if s == "ON"]
    off_rooms = [r for r, s in actions if s == "OFF"]
    parts = []
    if on_rooms:
        parts.append("Encendiendo " + ", ".join(on_rooms).lower())
    if off_rooms:
        parts.append("Apagando " + ", ".join(off_rooms).lower())
        assistant_text = generar_respuesta_humana(actions)

    return {"type": "actions", "actions": actions, "assistant_text": assistant_text}

# ----------------------- IA Gemini (Opcional) -----------------------
def ia_interpret_gemini(text):
    """Intenta usar Gemini, pero con schema simplificado"""
    if client is None:
        print("[WARN] Cliente Gemini no disponible")
        return None

    try:
        print(f"[INFO] 🌐 Llamando a Gemini API para: '{text}'")

        system_instruction = (
            "Eres un asistente para controlar luces. Habitaciones: SALA, CUARTO, BANIO, COCINA, PATIO.\n"
            "Responde en JSON: {\"commands\": [\"SALA ON\", \"COCINA OFF\", ...], \"message\": \"texto respuesta\"}\n"
            "Ejemplos:\n"
            "- 'enciende todas' -> {\"commands\": [\"SALA ON\", \"CUARTO ON\", \"BANIO ON\", \"COCINA ON\", \"PATIO ON\"]}\n"
            "- 'apaga la sala' -> {\"commands\": [\"SALA OFF\"]}\n"
            "- 'enciende cocina y apaga las demás' -> {\"commands\": [\"COCINA ON\", \"SALA OFF\", \"CUARTO OFF\", \"BANIO OFF\", \"PATIO OFF\"]}"
        )

        response = client.models.generate_content(
            model=IA_MODEL,
            contents=[text],
            config=types.GenerateContentConfig(
                system_instruction=system_instruction,
                response_mime_type="application/json"
            )
        )

        print(f"[INFO] 🌐 Gemini API respondió correctamente")

        txt = getattr(response, "text", None) or str(response)
        data = json.loads(txt)

        commands = data.get("commands", [])
        actions = []

        for cmd in commands:
            parts = cmd.strip().split()
            if len(parts) == 2:
                room = parts[0].upper()
                action = parts[1].upper()
                if room in ROOMS and action in ("ON", "OFF"):
                    actions.append((room, action))

        if actions:
            print(f"[INFO] 🌐 Gemini generó {len(actions)} acciones")
            return {
                "type": "actions",
                "actions": actions,
                "assistant_text": generar_respuesta_humana(actions)
            }
    except Exception as e:
        print(f"[ERROR] 🌐 Gemini API falló: {e}")

    return None

# ----------------------- Flask app -----------------------
app = Flask(__name__, static_folder=".", static_url_path="")

@app.route("/")
def index():
    return send_from_directory(app.root_path, "index.html")

@app.route("/api/rooms", methods=["GET"])
def api_rooms():
    return jsonify({"ok": True, "rooms": list(ROOMS.keys())})

@app.route("/api/stats", methods=["GET"])
def api_stats():
    """Endpoint para ver estadísticas de uso"""
    total = sum(stats.values())
    return jsonify({
        "ok": True,
        "stats": stats,
        "total_commands": total,
        "parser_percentage": round(stats["parser_rules"] / total * 100, 1) if total > 0 else 0,
        "gemini_percentage": round(stats["gemini_api"] / total * 100, 1) if total > 0 else 0
    })

@app.route("/api/command", methods=["POST"])
def api_command():
    data = request.json or {}
    text = (data.get("text") or "").strip()
    direct = bool(data.get("direct", False))

    if not text:
        return jsonify({"ok": False, "error": "No text provided"}), 400

    # Comando directo (botones / control manual) -> local y estricto
    if direct:
        m = re.match(r"^\s*([A-Za-z0-9_]+)\s+(ON|OFF|TOGGLE)\s*$", text.strip(), re.IGNORECASE)
        if m:
            room = m.group(1).upper()
            action = m.group(2).upper()
            if room not in ROOMS:
                return jsonify({"ok": False, "error": f"Habitación desconocida: {room}"}), 400
            cmd = f"{room} {action}"
            sent = send_cmd_to_arduino(cmd)
            spoken = f"{room} {action.lower()}"
            return jsonify({
                "ok": sent.get("ok", False),
                "action": action,
                "room": room,
                "serial_resp": sent.get("resp"),
                "error": sent.get("error"),
                "spoken_text": spoken
            })
        else:
            # Permitimos tambien formas como "SALA ON" o "COCINA OFF" sin regex estricto
            parts = text.strip().split()
            if len(parts) >= 2 and parts[0].upper() in ROOMS and parts[1].upper() in ("ON","OFF","TOGGLE"):
                room = parts[0].upper()
                action = parts[1].upper()
                cmd = f"{room} {action}"
                sent = send_cmd_to_arduino(cmd)
                spoken = f"{room} {action.lower()}"
                return jsonify({
                    "ok": sent.get("ok", False),
                    "action": action,
                    "room": room,
                    "serial_resp": sent.get("resp"),
                    "error": sent.get("error"),
                    "spoken_text": spoken
                })
            return jsonify({"ok": False, "error": "Formato inválido"}), 400

    # Para texto/voz: PREFERENCIA A LA API (Gemini) si está disponible — el usuario pidió que voz y escritura usen la API 100%
    parsed = None
    if client:
        parsed = ia_interpret_gemini(text)
        if parsed:
            stats["gemini_api"] += 1
            print(f"[INFO] ✅ Comando interpretado por GEMINI API: {text}")
            print(f"[STATS] Parser: {stats['parser_rules']} | Gemini: {stats['gemini_api']} | Fallos: {stats['failed']}")
        else:
            print(f"[INFO] ⚠️ Gemini no pudo interpretar, intentando PARSER local...")
    else:
        print(f"[INFO] Cliente Gemini no disponible — usando PARSER local directamente.")

    # Si Gemini no devolvió resultado, intentar parser local
    if not parsed:
        parsed = parse_smart_command(text)
        if parsed:
            stats["parser_rules"] += 1
            print(f"[INFO] ✅ Comando interpretado por PARSER DE REGLAS: {text}")
            print(f"[STATS] Parser: {stats['parser_rules']} | Gemini: {stats['gemini_api']} | Fallos: {stats['failed']}")
        else:
            stats["failed"] += 1
            print(f"[ERROR] ❌ Ni parser ni Gemini entendieron: {text}")
            print(f"[STATS] Parser: {stats['parser_rules']} | Gemini: {stats['gemini_api']} | Fallos: {stats['failed']}")

    # Si ninguno funcionó, devolver error hablable
    if not parsed:
        return jsonify({
            "ok": False,
            "error": "No pude interpretar el comando. Intenta ser más específico.",
            "spoken_text": "No entendí el comando"
        }), 200

    if parsed.get("type") == "ask":
        return jsonify({
            "ok": False,
            "detected": "ASK",
            "error": parsed.get("assistant_text", "¿Qué habitaciones?"),
            "spoken_text": parsed.get("assistant_text", "¿Qué habitaciones?")
        }), 200

    if parsed.get("type") != "actions":
        return jsonify({
            "ok": False,
            "error": "No detecté comandos válidos.",
            "spoken_text": "No detecté comandos"
        }), 200

   # Ejecutar acciones
    actions = parsed.get("actions", [])
    assistant_text = parsed.get("assistant_text", generar_respuesta_humana(actions))

    # PRIMERO ejecutamos (rápido)
    results = []
    for room, action in actions:
        cmd = f"{room} {action}"
        res = send_cmd_to_arduino(cmd)
        results.append({
            "cmd": cmd,
            "ok": res.get("ok", False),
            "resp": res.get("resp"),
            "error": res.get("error")
        })

    # LUEGO devolvemos (el navegador recibe esto y empieza a hablar)
    return jsonify({
        "ok": True,
        "actions_sent": results,
        "assistant_text": assistant_text,
        "spoken_text": assistant_text
    })
if __name__ == "__main__":
    port = APP_PORT 
    serial_info = find_serial_port()
    print(f"[INFO] Servidor en http://0.0.0.0:{port}")
    print(f"[INFO] Puerto serial: {serial_info} ({SERIAL_BAUD} baud)")
    app.run(host="0.0.0.0", port=port, debug=False, use_reloader=False)
