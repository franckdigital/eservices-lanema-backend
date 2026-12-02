"""Exports PDF et Excel : journal, grand livre, balance, compte financier."""
import io
from datetime import date

from . import services


def _f(v):
    return float(v) if v is not None else None


def _wb(titre, entetes, lignes, largeurs, montants=()):
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill

    wb = Workbook()
    ws = wb.active
    ws.title = titre[:30]
    ws.append(entetes)
    for c in ws[1]:
        c.font, c.fill, c.alignment = Font(bold=True, color="FFFFFF"), PatternFill("solid", fgColor="1F3A5F"), Alignment(horizontal="center", wrap_text=True)
    for l in lignes:
        ws.append(l)
    for i in montants:
        for row in ws.iter_rows(min_row=2, min_col=i, max_col=i):
            for c in row:
                c.number_format = "#,##0"
    for i, w in enumerate(largeurs, start=1):
        ws.column_dimensions[ws.cell(row=1, column=i).column_letter].width = w
    ws.freeze_panes = "A2"
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def balance_xlsx(b):
    lignes = [[l["compte"], l["intitule"], _f(l["report_debit"]), _f(l["report_credit"]), _f(l["mouvement_debit"]), _f(l["mouvement_credit"]), _f(l["solde_debiteur"]), _f(l["solde_crediteur"])] for l in b["lignes"]]
    t = b["totaux"]
    lignes.append(["TOTAL", "", _f(t["report_debit"]), _f(t["report_credit"]), _f(t["mouvement_debit"]), _f(t["mouvement_credit"]), _f(t["solde_debiteur"]), _f(t["solde_crediteur"])])
    return _wb("Balance", ["Compte", "Intitulé", "Report débit", "Report crédit", "Mouvement débit", "Mouvement crédit", "Solde débiteur", "Solde créditeur"], lignes, [10, 46, 16, 16, 16, 16, 16, 16], (3, 4, 5, 6, 7, 8))


def grand_livre_xlsx(g):
    lignes = [[l["date"], l["journal"], l["numero"], l["libelle"], l["tiers"] or "", _f(l["debit"]), _f(l["credit"]), _f(l["solde"]), l["lettrage"]] for l in g["lignes"]]
    return _wb(f"GL {g['compte']['numero']}", ["Date", "Journal", "N°", "Libellé", "Tiers", "Débit", "Crédit", "Solde cumulé", "Lettrage"], lignes, [12, 8, 20, 50, 28, 14, 14, 16, 9], (6, 7, 8))


def journal_xlsx(ecritures):
    lignes = []
    for e in ecritures:
        for l in e.lignes.all():
            lignes.append([e.date_ecriture, e.journal.code, e.numero or "brouillon", e.libelle, l.compte.numero, l.compte.intitule, l.tiers.raison_sociale if l.tiers else "", _f(l.debit), _f(l.credit)])
    return _wb("Journal", ["Date", "Journal", "N° écriture", "Libellé", "Compte", "Intitulé", "Tiers", "Débit", "Crédit"], lignes, [12, 8, 20, 46, 10, 36, 26, 14, 14], (8, 9))


def compte_financier_pdf(etats, exercice_code):
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.lib.units import cm
    from reportlab.platypus import PageBreak, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

    ss = getSampleStyleSheet()
    fmt = lambda v: f"{float(v):,.0f}".replace(",", " ")
    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, leftMargin=1.6 * cm, rightMargin=1.6 * cm, topMargin=1.6 * cm, bottomMargin=1.6 * cm, title=f"Compte financier {exercice_code}")

    def tableau(entetes, lignes, largeurs):
        t = Table([entetes] + lignes, colWidths=largeurs, repeatRows=1)
        t.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#1F3A5F")), ("TEXTCOLOR", (0, 0), (-1, 0), colors.white), ("FONTSIZE", (0, 0), (-1, -1), 8.5),
                               ("GRID", (0, 0), (-1, -1), 0.3, colors.HexColor("#C9D3E0")), ("ALIGN", (-1, 1), (-1, -1), "RIGHT")]))
        return t

    cr, bi = etats["compte_de_resultat"], etats["bilan"]
    el = [Paragraph(f"<b>Compte financier - Exercice {exercice_code}</b>", ss["Title"]), Paragraph("PROJET d'états de synthèse - modèle comptable à valider par l'Agent comptable. Montants en FCFA.", ss["BodyText"]), Spacer(1, 0.4 * cm),
          Paragraph("<b>Compte de résultat</b>", ss["Heading3"]),
          tableau(["Compte", "Charges", "Montant"], [[c["compte"], c["intitule"], fmt(c["montant"])] for c in cr["charges"]] + [["", "TOTAL CHARGES", fmt(cr["total_charges"])]], [2 * cm, 11 * cm, 4 * cm]), Spacer(1, 0.3 * cm),
          tableau(["Compte", "Produits", "Montant"], [[c["compte"], c["intitule"], fmt(c["montant"])] for c in cr["produits"]] + [["", "TOTAL PRODUITS", fmt(cr["total_produits"])], ["", "RÉSULTAT", fmt(cr["resultat"])]], [2 * cm, 11 * cm, 4 * cm]),
          PageBreak(), Paragraph("<b>Bilan simplifié</b>", ss["Heading3"]),
          tableau(["Compte", "Actif", "Montant"], [[c["compte"], c["intitule"], fmt(c["montant"])] for c in bi["actif"]] + [["", "TOTAL ACTIF", fmt(bi["total_actif"])]], [2 * cm, 11 * cm, 4 * cm]), Spacer(1, 0.3 * cm),
          tableau(["Compte", "Passif", "Montant"], [[c["compte"], c["intitule"], fmt(c["montant"])] for c in bi["passif"]] + [["", "TOTAL PASSIF", fmt(bi["total_passif"])]], [2 * cm, 11 * cm, 4 * cm])]
    doc.build(el)
    return buf.getvalue()


def periode_defaut():
    t = date.today()
    return date(t.year, 1, 1), t


__all__ = ["balance_xlsx", "grand_livre_xlsx", "journal_xlsx", "compte_financier_pdf", "services"]
