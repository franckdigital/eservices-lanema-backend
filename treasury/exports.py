"""Exports PDF et Excel des états de trésorerie."""
import io
from datetime import date


def _f(v):
    return float(v) if v is not None else None


def etat_xlsx(etat):
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill

    wb = Workbook()
    ws = wb.active
    ws.title = "État de trésorerie"
    ws["A1"] = f"État de trésorerie du {etat['du']:%d/%m/%Y} au {etat['au']:%d/%m/%Y}"
    ws["A1"].font = Font(bold=True, size=14)
    ws.append([])
    ws.append(["Type", "Compte ou caisse", "Solde d'ouverture", "Encaissements", "Décaissements", "Solde de clôture"])
    for c in ws[3]:
        c.font, c.fill, c.alignment = Font(bold=True, color="FFFFFF"), PatternFill("solid", fgColor="1F3A5F"), Alignment(horizontal="center", wrap_text=True)
    for l in etat["lignes"]:
        ws.append([l["type"], l["libelle"], _f(l["ouverture"]), _f(l["encaissements"]), _f(l["decaissements"]), _f(l["cloture"])])
    t = etat["total"]
    ws.append(["TOTAL", "", _f(t["ouverture"]), _f(t["encaissements"]), _f(t["decaissements"]), _f(t["cloture"])])
    for c in ws[ws.max_row]:
        c.font = Font(bold=True)
    ws.append([])
    ws.append(["Flux par origine", "", "", "Encaissements", "Décaissements"])
    for c in ws[ws.max_row]:
        c.font = Font(bold=True)
    for o in etat["par_origine"]:
        ws.append(["", o["origine"], "", _f(o["encaissements"]), _f(o["decaissements"])])
    for row in ws.iter_rows(min_row=4, min_col=3, max_col=6):
        for c in row:
            c.number_format = "#,##0"
    for i, w in enumerate([12, 44, 18, 18, 18, 18], start=1):
        ws.column_dimensions[ws.cell(row=3, column=i).column_letter].width = w
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def etat_pdf(etat):
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4, landscape
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.lib.units import cm
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

    f = lambda v: f"{float(v):,.0f}".replace(",", " ")
    ss = getSampleStyleSheet()
    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=landscape(A4), leftMargin=1.5 * cm, rightMargin=1.5 * cm, topMargin=1.5 * cm, bottomMargin=1.5 * cm, title="État de trésorerie")
    data = [["Type", "Compte ou caisse", "Ouverture", "Encaissements", "Décaissements", "Clôture"]]
    data += [[l["type"], l["libelle"], f(l["ouverture"]), f(l["encaissements"]), f(l["decaissements"]), f(l["cloture"])] for l in etat["lignes"]]
    t = etat["total"]
    data.append(["TOTAL", "", f(t["ouverture"]), f(t["encaissements"]), f(t["decaissements"]), f(t["cloture"])])
    tab = Table(data, colWidths=[2.2 * cm, 10 * cm, 3.6 * cm, 3.6 * cm, 3.6 * cm, 3.6 * cm], repeatRows=1)
    tab.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#1F3A5F")), ("TEXTCOLOR", (0, 0), (-1, 0), colors.white), ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
                             ("FONTNAME", (0, -1), (-1, -1), "Helvetica-Bold"), ("BACKGROUND", (0, -1), (-1, -1), colors.HexColor("#F1F4F8")), ("FONTSIZE", (0, 0), (-1, -1), 8.5),
                             ("GRID", (0, 0), (-1, -1), 0.3, colors.HexColor("#C9D3E0")), ("ALIGN", (2, 0), (-1, -1), "RIGHT")]))
    doc.build([Paragraph(f"<b>État de trésorerie</b> du {etat['du']:%d/%m/%Y} au {etat['au']:%d/%m/%Y}", ss["Heading2"]),
               Paragraph(f"Édité le {date.today():%d/%m/%Y} - montants en FCFA", ss["BodyText"]), Spacer(1, 0.4 * cm), tab])
    return buf.getvalue()


def mouvements_xlsx(mouvements):
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill

    wb = Workbook()
    ws = wb.active
    ws.title = "Mouvements"
    ws.append(["Date", "Compte", "Sens", "Montant", "Libellé", "Référence", "Origine", "Rapproché"])
    for c in ws[1]:
        c.font, c.fill, c.alignment = Font(bold=True, color="FFFFFF"), PatternFill("solid", fgColor="1F3A5F"), Alignment(horizontal="center")
    for m in mouvements:
        ws.append([m.date_mouvement, f"{m.compte.nom_banque} - {m.compte.numero_compte}", "Crédit" if m.type_mouvement == "CREDIT" else "Débit", _f(m.montant), m.libelle, m.reference, m.source, "Oui" if m.rapproche else "Non"])
    for row in ws.iter_rows(min_row=2, min_col=4, max_col=4):
        for c in row:
            c.number_format = "#,##0"
    for i, w in enumerate([12, 36, 10, 16, 50, 20, 18, 10], start=1):
        ws.column_dimensions[ws.cell(row=1, column=i).column_letter].width = w
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()
