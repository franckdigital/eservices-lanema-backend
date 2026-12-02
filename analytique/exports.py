"""Exports : rapport financier de projet (PDF, Excel) et résultat analytique (Excel)."""
import io
from datetime import date

from django.http import HttpResponse

XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def f(x):
    return f"{float(x or 0):,.0f}".replace(",", " ")


def reponse(contenu, nom, type_):
    r = HttpResponse(contenu, content_type=type_)
    r["Content-Disposition"] = f'attachment; filename="{nom}"'
    return r


def rapport_projet_pdf(p, r):
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
    from reportlab.lib.units import cm
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

    navy, grey = colors.HexColor("#1F3A5F"), colors.HexColor("#F1F4F8")
    ss = getSampleStyleSheet()
    h1 = ParagraphStyle("h1", parent=ss["Heading1"], fontName="Helvetica-Bold", fontSize=15, textColor=navy)
    h2 = ParagraphStyle("h2", parent=ss["Heading2"], fontName="Helvetica-Bold", fontSize=11, textColor=navy, spaceBefore=10)
    b = ParagraphStyle("b", parent=ss["BodyText"], fontName="Helvetica", fontSize=9, leading=12)

    def tab(rows, widths):
        t = Table(rows, colWidths=widths, repeatRows=1)
        t.setStyle(TableStyle([("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#C9D3E0")), ("BACKGROUND", (0, 0), (-1, 0), grey), ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
                               ("FONTSIZE", (0, 0), (-1, -1), 8.2), ("ALIGN", (1, 1), (-1, -1), "RIGHT"), ("VALIGN", (0, 0), (-1, -1), "TOP")]))
        return t

    S = [Paragraph(f"Rapport financier - {p.code}", h1), Paragraph(f"<b>{p.intitule}</b><br/>{p.direction.nom} · du {p.date_debut:%d/%m/%Y} au {p.date_fin:%d/%m/%Y} · édité le {date.today():%d/%m/%Y} (montants en FCFA)", b),
         Spacer(1, 0.3 * cm), Paragraph("Synthèse", h2),
         tab([["Financement", "Reçu", "Budget", "Engagé", "Liquidé", "Payé", "Éligible"], [f(r["financement"]), f(r["recu"]), f(r["budget"]), f(r["engage"]), f(r["liquide"]), f(r["paye"]), f(r["eligibles"])]],
             [2.4 * cm] * 7),
         Paragraph("Financements", h2),
         tab([["Convention", "Partenaire", "Montant", "Tranches prévues", "Reçu"]] + [[c["reference"], c["partenaire"], f(c["montant"]), f(c["tranches_prevues"]), f(c["recu"])] for c in r["conventions"]],
             [3.2 * cm, 4.6 * cm, 2.8 * cm, 3 * cm, 2.8 * cm]),
         Paragraph("Exécution du budget du projet", h2),
         tab([["Ligne", "Prévu", "Engagé", "Payé", "Disponible", "%"]] + [[f"{l['categorie_libelle']} - {l['libelle']}"[:48], f(l["prevu"]), f(l["engage"]), f(l["paye"]), f(l["disponible"]),
                                                                            f"{l['taux'] or 0} %"] for l in r["lignes"]], [6 * cm, 2.4 * cm, 2.4 * cm, 2.4 * cm, 2.4 * cm, 1.3 * cm]),
         Paragraph("Dépenses imputées", h2),
         tab([["Dossier", "Objet", "Liquidé", "Payé", "Éligible", "Facture"]] + [[d["numero"] or "", d["objet"][:40], f(d["liquide"]), f(d["paye"]), "Oui" if d["eligible"] else "Non", "Oui" if d["justifiee"] else "Non"]
                                                                                for d in r["depenses"]], [3 * cm, 6.2 * cm, 2.4 * cm, 2.4 * cm, 1.6 * cm, 1.6 * cm])]
    if r["alertes"]:
        S += [Paragraph("Points d'attention", h2)] + [Paragraph(f"• {a['titre']} - {a['detail']}", b) for a in r["alertes"]]
    buf = io.BytesIO()
    SimpleDocTemplate(buf, pagesize=A4, leftMargin=1.6 * cm, rightMargin=1.6 * cm, topMargin=1.6 * cm, bottomMargin=1.6 * cm, title=f"Rapport financier {p.code}").build(S)
    return buf.getvalue()


def _feuille(wb, titre, entete, rows, premiere=False):
    from openpyxl.styles import Font, PatternFill

    ws = wb.active if premiere else wb.create_sheet()
    ws.title = titre[:31]
    ws.append(entete)
    for c in ws[1]:
        c.font = Font(bold=True, color="FFFFFF")
        c.fill = PatternFill("solid", fgColor="1F3A5F")
    for r in rows:
        ws.append([float(v) if hasattr(v, "quantize") else v for v in r])
    for i in range(len(entete)):
        ws.column_dimensions[chr(65 + i)].width = 22
    return ws


def rapport_projet_xlsx(p, r):
    from openpyxl import Workbook

    wb = Workbook()
    _feuille(wb, "Budget", ["Catégorie", "Ligne", "Prévu", "Engagé", "Liquidé", "Payé", "Disponible"], [[l["categorie_libelle"], l["libelle"], l["prevu"], l["engage"], l["liquide"], l["paye"], l["disponible"]] for l in r["lignes"]], True)
    _feuille(wb, "Dépenses", ["Dossier", "Objet", "Date", "Ligne", "%", "Engagé", "Liquidé", "Payé", "Éligible", "Facture jointe"],
             [[d["numero"], d["objet"], str(d["date"]), d["ligne_libelle"], d["pourcentage"], d["engage"], d["liquide"], d["paye"], "Oui" if d["eligible"] else f"Non - {d['motif_ineligibilite']}",
               "Oui" if d["justifiee"] else "Non"] for d in r["depenses"]])
    _feuille(wb, "Financements", ["Convention", "Partenaire", "Montant", "Tranches prévues", "Reçu"], [[c["reference"], c["partenaire"], c["montant"], c["tranches_prevues"], c["recu"]] for c in r["conventions"]])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def analytique_xlsx(r, ex):
    from openpyxl import Workbook

    wb = Workbook()
    _feuille(wb, f"Résultat {ex.code}", ["Centre", "Type", "Recettes", "Dépenses", "Personnel", "Amortissements", "Consommations", "Charges directes", "Charges reçues", "Coût complet",
                                        "Contribution", "Résultat"],
             [[c["libelle"], c["type"], c["recettes"], c["depenses"], c["personnel"], c["amortissements"], c["consommations"], c["charges_directes"], c["charges_recues"], c["cout_complet"],
               c["contribution"], c["resultat"]] for c in r["centres"]], True)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()
