"""Correcciones del Dr. del 2026-12-03 en el Sheet (pestañas nuevas + tarifas).

  - ESTETICA: ingresos del consultorio por procedimientos de estética (toxina,
    ácido hialurónico, Harmonyca, Sculptra, láser…). Se pre-llena con lo que hay
    en la agenda desde noviembre, SIN valor: Silvia lo confirma y lo escribe
    (los precios de la agenda vienen en formatos mezclados y con abonos).
  - FACTURADO: lo que se facturó oficialmente en el mes (para impuestos). El
    dashboard lo muestra al final de Finanzas junto a la cifra real.
  - GASTOS FIJOS: "Terapias post lifting" 600.000 por cirugía de lifting
    (Tipo POR CX LIFTING) y "Esteticista (pago por día)" (EVENTUAL: se anota
    lo pagado en GASTOS DEL MES con ese mismo concepto).

Uso:  python -m tools.finanzas.setup_estetica            (simulación)
      python -m tools.finanzas.setup_estetica --aplicar  (escribe)
"""
import re
import sys
from datetime import date, timedelta

from tools.agenda import citas_bot
from tools.core import env_loader
from tools.finanzas.read_finanzas import open_sheet_rw

ESTETICA_HDR = ["Fecha", "Paciente", "Procedimiento", "Valor", "Nota"]
FACTURADO_HDR = ["Mes", "Valor facturado", "Nota"]
NUEVOS_FIJOS = [
    ["Terapias post lifting", "Costo variable", "POR CX LIFTING", 600000, "12/2026", "",
     "Por cada cirugía de lifting facial: tercio medio, cuello, deep plane (Dr., 3-dic-2026)"],
    ["Esteticista (pago por día)", "Estética", "EVENTUAL", 0, "", "",
     "Anotar lo pagado en GASTOS DEL MES con este mismo concepto"],
]
_ESTETICA = re.compile(r"toxina|botox|harmonyca|sculptra|hialur|\bAH\b|volux|l[aá]ser|"
                       r"\bunid\b|\bund\b|relleno|peeling|bioestimul", re.I)
_NO = re.compile(r"control|\bcx\b|cirug|inauguraci|diplomado|capacitaci", re.I)


# Silvia escribe el precio en el evento del calendario (título o descripción):
#   "VALOR 1.060.000" · "valor: $350.000" · "VALOR 1.060" (miles, como en la agenda)
_VALOR = re.compile(r"valor\s*:?\s*\$?\s*\(?\s*(\d[\d\.,]*)", re.I)
NOTA_SIN_VALOR = "Falta el valor: escribir en el evento del calendario VALOR 350.000"
NOTA_CON_VALOR = "Valor tomado del calendario"


def _valor_evento(ev: dict) -> int | None:
    texto = f"{ev.get('summary') or ''} {ev.get('description') or ''}"
    m = _VALOR.search(re.sub(r"<[^>]+>", " ", texto))
    if not m:
        return None
    digitos = re.sub(r"[^\d]", "", m.group(1).split(",")[0])
    if not digitos:
        return None
    v = int(digitos)
    return v * 1000 if v < 100000 else v     # "1.060" / "350" = miles de pesos


def _agenda_estetica(desde: str, hasta: str) -> list[list]:
    token = citas_bot._token()
    eventos = citas_bot._eventos(token, env_loader.get("GOOGLE_CALENDAR_ID"), desde)
    filas = []
    for ev in eventos:
        inicio = (ev.get("start") or {}).get("dateTime") or (ev.get("start") or {}).get("date") or ""
        titulo = (ev.get("summary") or "").strip()
        if ev.get("status") == "cancelled" or not (desde <= inicio[:10] <= hasta):
            continue
        if not _ESTETICA.search(titulo) or _NO.search(titulo):
            continue
        paciente = re.split(r"[\(\-/|]", titulo)[0].strip()
        d = date.fromisoformat(inicio[:10])
        valor = _valor_evento(ev)
        filas.append([d.strftime("%d/%m/%Y"), paciente, titulo,
                      valor if valor else "", NOTA_CON_VALOR if valor else NOTA_SIN_VALOR])
    return sorted(filas, key=lambda f: f[0][6:] + f[0][3:5] + f[0][:2])


def _clave(fecha: str, paciente: str) -> tuple:
    """(fecha DD/MM/YYYY, primer+segundo token del nombre) para no duplicar filas."""
    toks = citas_bot._tokens(paciente)
    return (fecha.strip(), " ".join(toks[:2]))


def sync_estetica(desde: str = "2026-11-01", aplicar: bool = True) -> int:
    """ESTETICA sale del calendario: Silvia escribe "VALOR 350.000" en el evento.
      - Agrega los inyectables/estética nuevos de la agenda (hasta hoy), con su
        valor si el evento lo trae.
      - A las filas que siguen SIN valor les copia el VALOR que Silvia haya puesto
        después en el evento. Nunca pisa un valor ya escrito en el Sheet.
      - No re-agrega filas viejas borradas a mano (solo mira los últimos 3 días).
    Corre en cada ejecución de main.py. Devuelve cuántas filas agregó/completó."""
    hoy = date.today().isoformat()
    sh = open_sheet_rw()
    ws = sh.worksheet("ESTETICA")
    filas = ws.get_all_values()
    ya = {_clave(r[0], r[1]) for r in filas[1:] if len(r) > 1 and r[0].strip()}

    # 1) Completar valores pendientes con lo que Silvia puso en el calendario
    agenda = {_clave(f[0], f[1]): f for f in _agenda_estetica(desde, hoy)}
    completadas = []
    for i, r in enumerate(filas[1:], start=2):
        if len(r) < 2 or not r[0].strip() or (len(r) > 3 and r[3].strip()):
            continue
        f = agenda.get(_clave(r[0], r[1]))
        if f and f[3]:
            completadas.append({"range": f"D{i}:E{i}", "values": [[f[3], NOTA_CON_VALOR]]})
    if completadas and aplicar:
        ws.batch_update(completadas, value_input_option="RAW")
    # Solo días recientes: si alguien borró una fila vieja a propósito, no vuelve.
    ultimo = max((date.fromisoformat(desde),
                  *[date(int(r[0][6:10]), int(r[0][3:5]), int(r[0][:2]))
                    for r in filas[1:] if re.fullmatch(r"\d{2}/\d{2}/\d{4}", r[0].strip())]))
    inicio = max(date.fromisoformat(desde), ultimo - timedelta(days=3)).isoformat()
    nuevas = [f for k, f in agenda.items() if f[0] and k not in ya
              and date(int(f[0][6:]), int(f[0][3:5]), int(f[0][:2])).isoformat() >= inicio]
    if nuevas and aplicar:
        ws.append_rows(nuevas, value_input_option="RAW")
    return len(nuevas) + len(completadas)


def main():
    aplicar = "--aplicar" in sys.argv
    if "--sync" in sys.argv:
        print("Filas nuevas en ESTETICA:", sync_estetica(aplicar=aplicar))
        return
    # setup_sheet.py no va a git (trae la nómina): solo existe en este PC.
    # Importarlo arriba tumbó el cron de Railway del 7 al 11-dic.
    from tools.finanzas.setup_sheet import _crear
    sh = open_sheet_rw()
    print("MODO:", "APLICAR" if aplicar else "SIMULACIÓN (agrega --aplicar para escribir)")

    hoy = date.today().isoformat()
    estetica = _agenda_estetica("2026-11-01", hoy)
    for f in estetica:
        print("  ESTETICA", f[0], "|", f[2][:70])
    ws = _crear(sh, "ESTETICA", ESTETICA_HDR, estetica, aplicar)
    if ws:
        ws.format("D2:D1000", {"numberFormat": {"type": "CURRENCY", "pattern": "$#,##0"}})

    ws = _crear(sh, "FACTURADO", FACTURADO_HDR,
                [["10/2026", "", ""], ["11/2026", "", ""], ["12/2026", "", ""]], aplicar)
    if ws:
        ws.format("A2:A1000", {"numberFormat": {"type": "TEXT"}})
        ws.format("B2:B1000", {"numberFormat": {"type": "CURRENCY", "pattern": "$#,##0"}})

    fijos = sh.worksheet("GASTOS FIJOS")
    ya = {r[0].strip().lower() for r in fijos.get_all_values()[1:] if r and r[0].strip()}
    for fila in NUEVOS_FIJOS:
        if fila[0].lower() in ya:
            print(f"- GASTOS FIJOS {fila[0]}: ya está")
            continue
        print(f"+ GASTOS FIJOS {fila[0]} ({fila[2]}, {fila[3]})")
        if aplicar:
            fijos.append_row(fila, value_input_option="USER_ENTERED")


if __name__ == "__main__":
    main()
