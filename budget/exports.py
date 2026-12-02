"""Exports PDF et Excel de la situation budgétaire."""
import io
from datetime import date

COLONNES = [
    ("Code", "code"), ("Libellé", "libelle"), ("Direction", "direction_nom"), ("Nature", "nature"),
    ("Crédit initial", "credit_initial"), ("Virements", "virements_nets"), ("Crédit actuel", "credit_actuel"),
    ("Engagé", "engage"), ("Liquidé", "liquide"), ("Ordonnancé", "ordonnance"), ("Payé", "paye"),
    ("Disponible", "disponible"), ("% engagé", "taux_engagement"), ("% payé", "taux_paiement"),
]
MONTANTS = {"credit_initial", "virements_nets", "credit_actuel", "engage", "liquide", "ordonnance", "paye", "disponible"}


def _val(row, cle):
    v = row.get(cle)
    return float(v) if cle in MONTANTS and v is not None else v


def situation_xlsx(exercice, lignes, total):
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side

    wb = Workbook()
    ws = wb.active
    ws.title = "Situation budgétaire"
    ws["A1"] = f"Situation budgétaire - Exercice {exercice.code}"
    ws["A1"].font = Font(bold=True, size=14)
    ws["A2"] = f"Édité le {date.today():%d/%m/%Y} - montants en FCFA"
    entete = [c[0] for c in COLONNES]
    ws.append([])
    ws.append(entete)
    fond = PatternFill("solid", fgColor="1F3A5F")
    fin = Side(style="thin", color="C9D3E0")
    for cell in ws[4]:
        cell.font, cell.fill, cell.alignment = Font(bold=True, color="FFFFFF"), fond, Alignment(horizontal="center", vertical="center", wrap_text=True)
    for l in lignes:
        ws.append([_val(l, k) for _, k in COLONNES])
    ligne_total = ["TOTAL", "", "", ""] + [float(total[k]) for _, k in COLONNES[4:12]] + [total["taux_engagement"], total["taux_paiement"]]
    ws.append(ligne_total)
    for cell in ws[ws.max_row]:
        cell.font = Font(bold=True)
        cell.fill = PatternFill("solid", fgColor="F1F4F8")
    for row in ws.iter_rows(min_row=5, max_row=ws.max_row):
        for i, cell in enumerate(row):
            cell.border = Border(top=fin, bottom=fin, left=fin, right=fin)
            if 4 <= i <= 11:
                cell.number_format = "#,##0"
            if i >= 12 and cell.value is not None:
                cell.number_format = '0.0"%"'
    for i, largeur in enumerate([16, 38, 34, 16] + [15] * 8 + [10, 10], start=1):
        ws.column_dimensions[ws.cell(row=4, column=i).column_letter].width = largeur
    ws.freeze_panes = "C5"
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def situation_pdf(exercice, lignes, total):
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4, landscape
    from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
    from reportlab.lib.units import cm
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

    def f(v):
        return "-" if v is None else f"{float(v):,.0f}".replace(",", " ")

    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=landscape(A4), leftMargin=1 * cm, rightMargin=1 * cm, topMargin=1.2 * cm, bottomMargin=1.2 * cm,
                            title=f"Situation budgétaire {exercice.code}")
    ss = getSampleStyleSheet()
    petit = ParagraphStyle("p", parent=ss["BodyText"], fontSize=6.5, leading=8)
    elements = [Paragraph(f"<b>Situation budgétaire - Exercice {exercice.code}</b>", ss["Heading2"]),
                Paragraph(f"Édité le {date.today():%d/%m/%Y} - montants en FCFA", ss["BodyText"]), Spacer(1, 0.3 * cm)]
    cols = [("Code", "code"), ("Libellé", "libelle"), ("Direction", "direction_nom"), ("Crédit actuel", "credit_actuel"), ("Engagé", "engage"),
            ("Liquidé", "liquide"), ("Ordonnancé", "ordonnance"), ("Payé", "paye"), ("Disponible", "disponible"), ("% eng.", "taux_engagement")]
    data = [[c[0] for c in cols]]
    for l in lignes:
        data.append([Paragraph(str(l["code"]), petit), Paragraph(l["libelle"], petit), Paragraph(l["direction_nom"], petit)]
                    + [f(l[k]) for _, k in cols[3:9]] + ["-" if l["taux_engagement"] is None else f"{l['taux_engagement']}%"])
    data.append(["TOTAL", "", ""] + [f(total[k]) for _, k in cols[3:9]] + ["-" if total["taux_engagement"] is None else f"{total['taux_engagement']}%"])
    t = Table(data, colWidths=[2.4 * cm, 6.4 * cm, 4.6 * cm] + [2.4 * cm] * 6 + [1.5 * cm], repeatRows=1)
    t.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#1F3A5F")), ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("FONTSIZE", (0, 0), (-1, -1), 6.5), ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"), ("FONTNAME", (0, -1), (-1, -1), "Helvetica-Bold"),
        ("BACKGROUND", (0, -1), (-1, -1), colors.HexColor("#F1F4F8")), ("GRID", (0, 0), (-1, -1), 0.3, colors.HexColor("#C9D3E0")),
        ("ALIGN", (3, 0), (-1, -1), "RIGHT"), ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
    ]))
    elements.append(t)
    doc.build(elements)
    return buf.getvalue()
