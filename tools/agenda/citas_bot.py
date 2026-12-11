"""Citas que vinieron del bot, leídas del Google Calendar del Dr.

Por qué el calendario y no el Sheet: la columna `Citas Bot` del Sheet la llena
la asistente a mano y casi nunca se llenaba. El 2026-10-19 el Dr. vio que el
dashboard decía 5 citas del bot desde mayo cuando en su agenda había 22. El
calendario es donde de verdad queda cada cita, así que es la fuente.

Cuenta como cita del bot:
- los eventos que creó el bot (extendedProperties.private.origen =
  "asistente-virtual"), y
- los que la secretaria creó a mano con "BOT" en el título (leads del bot que
  ella cerró por teléfono).

Solo primeras veces: se excluyen segundas citas, controles y cirugías, para
que se compare igual que las "Citas Agendadas" del Sheet. Las cirugías de
pacientes del bot se cuentan aparte.

La fecha es la de CREACIÓN del evento (el día en que se agendó), igual que el
Sheet, que anota el día en que se cerró la cita y no el de la consulta.
"""
import json
import re
from datetime import datetime, timedelta, timezone

import requests

from tools.core import env_loader
from tools.core.logger import get_logger

logger = get_logger("agenda.citas_bot")

API = "https://www.googleapis.com/calendar/v3"
COLOMBIA = timezone(timedelta(hours=-5))
ORIGEN_BOT = "asistente-virtual"

_BOT = re.compile(r"\bbot\b", re.I)
_NO_PRIMERA = re.compile(r"segunda|control|revisi[oó]n", re.I)
_CIRUGIA = re.compile(r"\bcx\b|cirug|pre ?cx", re.I)
COLOR_CIRUGIA = "9"


def _token() -> str | None:
    from google.auth.transport.requests import Request
    from google.oauth2 import service_account

    # Cloud-friendly: en Railway el JSON va como contenido, no como archivo.
    contenido = env_loader.get_optional("GOOGLE_CALENDAR_CREDENTIALS_CONTENT")
    ruta = env_loader.get_optional("GOOGLE_CALENDAR_CREDENTIALS")
    if contenido:
        info = json.loads(contenido)
    elif ruta:
        with open(ruta, encoding="utf-8") as f:
            info = json.load(f)
    else:
        return None
    creds = service_account.Credentials.from_service_account_info(
        # La delegación del dominio solo autoriza este scope; acá solo se lee.
        info, scopes=["https://www.googleapis.com/auth/calendar"])
    sujeto = env_loader.get_optional("GOOGLE_IMPERSONAR")
    if sujeto:
        creds = creds.with_subject(sujeto)
    creds.refresh(Request())
    return creds.token


_CACHE: dict = {}


def _eventos(token: str, calendario: str, desde: str) -> list:
    if (calendario, desde) in _CACHE:
        return _CACHE[(calendario, desde)]
    items, pagina = [], None
    while True:
        params = {"timeMin": f"{desde}T00:00:00-05:00", "singleEvents": "true",
                  "maxResults": "2500", "showDeleted": "false"}
        if pagina:
            params["pageToken"] = pagina
        r = requests.get(f"{API}/calendars/{calendario}/events",
                         headers={"Authorization": f"Bearer {token}"},
                         params=params, timeout=30)
        r.raise_for_status()
        data = r.json()
        items += data.get("items", [])
        pagina = data.get("nextPageToken")
        if not pagina:
            _CACHE[(calendario, desde)] = items
            return items


def clasificar(ev: dict) -> str | None:
    """'cita', 'cirugia' o None si el evento no es del bot."""
    titulo = ev.get("summary") or ""
    privadas = (ev.get("extendedProperties") or {}).get("private") or {}
    if not (privadas.get("origen") == ORIGEN_BOT or _BOT.search(titulo)):
        return None
    if ev.get("colorId") == COLOR_CIRUGIA or _CIRUGIA.search(titulo):
        return "cirugia"
    if _NO_PRIMERA.search(titulo):
        return None
    return "cita"


_NO_NOMBRE = {"del", "los", "las", "bot", "pago", "cita", "presencial", "primera", "vez",
              "paga", "efectivo", "llamada", "vic", "consulta", "virtual", "telemedicina"}


def _tokens(nombre: str) -> list[str]:
    import unicodedata
    s = unicodedata.normalize("NFKD", str(nombre)).encode("ascii", "ignore").decode().lower()
    return [t for t in re.findall(r"[a-z]+", s) if len(t) > 2 and t not in _NO_NOMBRE]


def _nombre_evento(titulo: str) -> list[str]:
    """'(LA VIC)Sandra Garcia BOT- / cx …' → ['sandra', 'garcia']."""
    titulo = re.sub(r"^\s*\([^)]*\)", "", titulo or "")  # prefijo tipo "(LA VIC)"
    return _tokens(re.split(r"[\(\-/|]", titulo)[0])


_PRIMERA_VEZ = re.compile(r"primera vez|valoraci[oó]n", re.I)


def _es_primera_vez_silvia(ev: dict, tipo_evento) -> bool:
    """Consulta de primera vez puesta por el equipo (no el bot ni YURI).
    Pide "primera vez"/"valoración" en el título: "Hialuronidasa… se le abonan
    ($200) consulta" no es una cita nueva (se contaba, 2026-12-11)."""
    titulo = ev.get("summary") or ""
    return (tipo_evento(ev) == "consulta" and bool(_PRIMERA_VEZ.search(titulo))
            and not _NO_PRIMERA.search(titulo) and "LLAMADA" not in titulo.upper())


def _paciente_silvia(ev: dict) -> tuple[list[str], str]:
    """(tokens del nombre, celular de 10 dígitos o '') de un evento del equipo."""
    desc = re.sub(r"<[^>]+>", " ", ev.get("description") or "")
    m = re.search(r"Paciente:\s*(.+?)\s+(?:Documento|Fecha|Celular|$)", desc)
    toks = _tokens(m.group(1)) if m else _nombre_evento(ev.get("summary") or "")
    tel = re.search(r"Celular:\s*\+?\s*(?:57)?\s*(3\d{9})", desc)
    return toks, tel.group(1) if tel else ""


def _chat_del_bot(toks: list[str], tel: str, creado: str, contactos: list) -> bool:
    """¿La paciente le escribió al WhatsApp del bot ANTES de que se anotara la cita?
    Por celular, o por nombre completo: primer nombre + último apellido y, si el
    evento trae 3 o más palabras, 3 de ellas. Solo nombre+segundo nombre daba
    falsos ("maria eugenia" = cualquier María Eugenia)."""
    for nombre, tels, inicio in contactos:
        if inicio and inicio[:10] > creado[:10]:
            continue
        if tel and tel in tels:
            return True
        palabras = set(re.findall(r"[a-z]+", nombre))
        if (len(toks) >= 2 and toks[0] in palabras and toks[-1] in palabras
                and len(set(toks) & palabras) >= min(3, len(toks))):
            return True
    return False


def pacientes_bot(date_start: str) -> list[list[str]]:
    """Nombres (tokens) de los pacientes que llegaron por el bot, según la agenda.

    Sirve para atribuir al bot la cirugía de un paciente cuya primera cita la
    agendó el bot, aunque en PROCEDIMIENTOS diga 'Asistente' (Dr., 2026-12-03:
    "en asistente calcula todo el dato de ingresos de cirugía"). Los nombres
    nunca salen de este proceso: data.json es público.
    """
    calendario = env_loader.get_optional("GOOGLE_CALENDAR_ID")
    try:
        token = _token()
        if not token or not calendario:
            return []
        eventos = _eventos(token, calendario, date_start)
    except Exception as e:
        logger.warning(f"No se pudo leer el calendario (pacientes del bot): {e}")
        return []
    out = []
    for ev in eventos:
        if ev.get("status") == "cancelled":
            continue
        privadas = (ev.get("extendedProperties") or {}).get("private") or {}
        if privadas.get("origen") == ORIGEN_BOT or _BOT.search(ev.get("summary") or ""):
            t = _nombre_evento(ev.get("summary") or "")
            if len(t) >= 2:
                out.append(t)
    return out


def es_paciente_bot(nombre: str, pacientes: list[list[str]]) -> bool:
    """Mismo primer nombre y al menos un apellido/segundo nombre en común."""
    t = _tokens(nombre)
    if len(t) < 2:
        return False
    return any(p[0] == t[0] and set(p[1:]) & set(t[1:]) for p in pacientes)


def get_bot_calendar_daily(date_start: str) -> dict:
    """{'YYYY-MM-DD': {'citas': n, 'cirugias': n}} por fecha de creación.

    Devuelve {} si no hay credenciales o falla: no debe tumbar el dashboard.
    """
    calendario = env_loader.get_optional("GOOGLE_CALENDAR_ID")
    try:
        token = _token()
        if not token or not calendario:
            logger.info("Calendar sin configurar: se omiten las citas del bot")
            return {}
        # El evento puede ser de una fecha posterior a su creación, pero no
        # anterior: con pedir desde date_start alcanza.
        eventos = _eventos(token, calendario, date_start)
    except Exception as e:
        logger.warning(f"No se pudo leer el calendario: {e}")
        return {}

    from tools.agenda.agenda_mes import tipo_evento
    from tools.pancake.bot_citas import contactos_bot

    daily: dict = {}

    def _dia(f):
        return daily.setdefault(f, {"citas": 0, "cirugias": 0, "citas_silvia": 0})

    pacientes_del_bot = []
    candidatas = []
    for ev in eventos:
        if ev.get("status") == "cancelled" or not ev.get("created"):
            continue
        creado = datetime.fromisoformat(ev["created"].replace("Z", "+00:00"))
        fecha = creado.astimezone(COLOMBIA).date().isoformat()
        tipo = clasificar(ev)
        if tipo:
            t = _nombre_evento(ev.get("summary") or "")
            if len(t) >= 2:
                pacientes_del_bot.append(t)
            if fecha >= date_start:
                _dia(fecha)["citas" if tipo == "cita" else "cirugias"] += 1
            continue
        if _es_primera_vez_silvia(ev, tipo_evento):
            candidatas.append((ev["created"], fecha, ev))

    # Citas de Silvia (Dr., 2026-12-11): consultas de PRIMERA VEZ que ella pone
    # en la agenda, por fecha de creación. No le cuentan:
    #  - la misma paciente dos veces (la "Cita Médica Asignada" que genera la
    #    clínica al llegar repite la cita que ya estaba);
    #  - pacientes que el bot ya agendó (ya cuentan para el bot);
    #  - pacientes que le escribieron al WhatsApp del bot (Pancake): esas son
    #    del bot aunque Silvia escriba el evento → suman al bot.
    contactos = contactos_bot(date_start)
    vistas: list = []
    movidas = 0
    for _, fecha, ev in sorted(candidatas, key=lambda x: x[0]):
        toks, tel = _paciente_silvia(ev)
        if len(toks) < 2:
            continue
        mismo = lambda otro: toks[0] in otro and toks[1] in otro
        repetida = any(mismo(v) for v in vistas)
        vistas.append(toks)
        if repetida or any(mismo(b) for b in pacientes_del_bot) or fecha < date_start:
            continue
        if _chat_del_bot(toks, tel, ev["created"], contactos):
            _dia(fecha)["citas"] += 1
            movidas += 1
            continue
        _dia(fecha)["citas_silvia"] += 1
    if movidas:
        logger.info(f"{movidas} cita(s) anotadas por Silvia eran de chats del bot: cuentan para el bot")

    logger.info(f"Calendar bot: {sum(d['citas'] for d in daily.values())} citas y "
                f"{sum(d['cirugias'] for d in daily.values())} cirugías; Silvia "
                f"{sum(d['citas_silvia'] for d in daily.values())} citas desde {date_start}")
    return dict(sorted(daily.items()))
