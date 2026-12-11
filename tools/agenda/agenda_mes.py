"""Cirugías y citas del mes en curso y del siguiente, leídas del Google Calendar del Dr.

Pedido del 2026-12-05: que el Dr. vea arriba, fijo en todas las pestañas, cuántas
cirugías y citas tiene este mes y el próximo. A diferencia de citas_bot.py, acá
cuenta TODA la agenda (no solo el bot) y por la fecha de la cita, no la de creación.

Cómo se clasifica (convención de colores de la secretaria):
- colorId 9 (azul)                → cirugía. Solo el color: el título de los
  controles también dice "cx blefaro…" y no son cirugías.
- colorId 5 (festivo) y 6 (facturas/administrativo), eventos de día completo
  y títulos "festivo"                                       → no cuentan.
- el resto                        → cita, separada en consulta / control /
  procedimiento (toxina, ácido hialurónico, láser, retoques sin cirugía…).

Al data.json (público) solo salen conteos: nunca nombres, cédulas ni teléfonos.
"""
import re
from datetime import date, datetime

from tools.agenda.citas_bot import COLOMBIA, COLOR_CIRUGIA, _eventos, _token
from tools.core import env_loader
from tools.core.logger import get_logger

logger = get_logger("agenda.agenda_mes")

COLORES_FUERA = {"5", "6"}
_FESTIVO = re.compile(r"festivo", re.I)
_CONTROL = re.compile(r"control|retoque|revisi[oó]n|post ?op", re.I)
_CONSULTA = re.compile(r"consulta|primera vez|segunda vez|valoraci[oó]n|\(bot\)|\bbot\b|se opera|operar", re.I)

MESES = ["Enero", "Febrero", "Marzo", "Abril", "Mayo", "Junio", "Julio",
         "Agosto", "Septiembre", "Octubre", "Noviembre", "Diciembre"]


def tipo_evento(ev: dict) -> str | None:
    """'cirugia', 'consulta', 'control', 'procedimiento' o None si no es cita."""
    if ev.get("status") == "cancelled":
        return None
    inicio = ev.get("start") or {}
    if "dateTime" not in inicio:  # día completo: recordatorios, viajes
        return None
    titulo = ev.get("summary") or ""
    if ev.get("colorId") in COLORES_FUERA or _FESTIVO.search(titulo):
        return None
    if ev.get("colorId") == COLOR_CIRUGIA:
        return "cirugia"
    if _CONTROL.search(titulo):
        return "control"
    if _CONSULTA.search(titulo):
        return "consulta"
    return "procedimiento"


# ── ¿El paciente es de Medellín? (pedido del Dr. 2026-12-11) ──
# 1) Lo que diga el evento manda: "(viene de Medellín)", "CIUDAD Medellín",
#    Envigado, Itagüí… Si Silvia escribe "CIUDAD <otra>", NO es de Medellín.
# 2) Si no dice nada, la cédula: dónde se EXPIDIÓ (aproximado, no dónde vive).
_MEDELLIN = re.compile(r"medell|antioqu|envigado|itag[uü]i|sabaneta|rionegro|\bbello\b|la estrella", re.I)
_CIUDAD = re.compile(r"ciudad\s*:?\s*([a-záéíóúñ ]{3,20})", re.I)
_NUMERO = re.compile(r"(?<![\d+])(\d[\d\.]{6,13})(?!\d)")
_CC_ANTIOQUIA_8 = ("15", "32", "42", "43", "70", "71", "98")
_CC_ANTIOQUIA_10 = ("1017", "1020", "1035", "1036", "1037", "1038", "1039", "1040",
                    "1045", "1046", "1128", "1152", "1214", "1216")


def es_de_medellin(ev: dict) -> bool:
    texto = f"{ev.get('summary') or ''} {re.sub(r'<[^>]+>', ' ', ev.get('description') or '')}"
    ciudad = _CIUDAD.search(texto)
    if ciudad:
        return bool(_MEDELLIN.search(ciudad.group(1)))
    if _MEDELLIN.search(texto):
        return True
    for n in (x.replace(".", "") for x in _NUMERO.findall(texto)):
        if n.endswith("000") or (len(n) == 10 and n[0] == "3"):  # plata o celular
            continue
        if len(n) == 8:
            return n.startswith(_CC_ANTIOQUIA_8)
        if len(n) == 10:
            return n.startswith(_CC_ANTIOQUIA_10)
        if len(n) == 7:
            return n.startswith("8")
    return False


def _mes_siguiente(y: int, m: int) -> tuple[int, int]:
    return (y + 1, 1) if m == 12 else (y, m + 1)


def resumir(eventos: list, hoy: date, ahora: datetime) -> list[dict]:
    """Un bloque por mes (en curso y siguiente) con cirugías y citas."""
    meses = [(hoy.year, hoy.month), _mes_siguiente(hoy.year, hoy.month)]
    vacio = lambda: {"total": 0, "hechas": 0, "por_hacer": 0, "medellin": 0}
    out = {f"{y}-{m:02d}": {
        "mes": f"{y}-{m:02d}", "label": MESES[m - 1], "en_curso": i == 0,
        "cirugias": vacio(), "citas": {**vacio(), "consultas": 0, "controles": 0, "procedimientos": 0},
        "proxima_cirugia": None,
    } for i, (y, m) in enumerate(meses)}

    for ev in eventos:
        tipo = tipo_evento(ev)
        if not tipo:
            continue
        inicio = datetime.fromisoformat(ev["start"]["dateTime"].replace("Z", "+00:00")).astimezone(COLOMBIA)
        bloque = out.get(inicio.strftime("%Y-%m"))
        if not bloque:
            continue
        grupo = bloque["cirugias"] if tipo == "cirugia" else bloque["citas"]
        grupo["total"] += 1
        grupo["hechas" if inicio < ahora else "por_hacer"] += 1
        if es_de_medellin(ev):
            grupo["medellin"] += 1
        if tipo == "cirugia":
            dia = inicio.date().isoformat()
            if inicio >= ahora and (not bloque["proxima_cirugia"] or dia < bloque["proxima_cirugia"]):
                bloque["proxima_cirugia"] = dia
        else:
            bloque["citas"][{"consulta": "consultas", "control": "controles",
                             "procedimiento": "procedimientos"}[tipo]] += 1
    return list(out.values())


def get_agenda_meses(hoy: date | None = None) -> list[dict]:
    """[] si no hay credenciales o falla: no debe tumbar el dashboard."""
    ahora = datetime.now(COLOMBIA)
    hoy = hoy or ahora.date()
    calendario = env_loader.get_optional("GOOGLE_CALENDAR_ID")
    try:
        token = _token()
        if not token or not calendario:
            logger.info("Calendar sin configurar: se omite la agenda del mes")
            return []
        eventos = _eventos(token, calendario, hoy.replace(day=1).isoformat())
    except Exception as e:
        logger.warning(f"No se pudo leer la agenda del mes: {e}")
        return []
    meses = resumir(eventos, hoy, ahora)
    for b in meses:
        logger.info(f"Agenda {b['label']}: {b['cirugias']['total']} cirugías, {b['citas']['total']} citas")
    return meses
