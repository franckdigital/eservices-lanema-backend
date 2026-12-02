"""Exports du Lot 12 : rapport périodique (PDF et Excel), tableaux exportables."""
import io
from datetime import date
from decimal import Decimal

from django.http import HttpResponse

XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def jsonable(x):
    if isinstance(x, Decimal):
        return str(x)
    if isinstance(x, date):
        return x.isoformat()
    if isinstance(x, dict):
        return {k: jsonable(v) for k, v in x.items()}
    if isinstance(x, (list, tuple)):
        return [jsonable(v) for v in x]
    return x


def f(x):
    return "—" if x is None else f"{float(x):,.0f}".replace(",", " ")


def v(k):
    if k["valeur"] is None:
        return "—"
    return f"{k['valeur']} {k['unite']}".strip()


def reponse(contenu, nom, type_):
    r = HttpResponse(contenu, content_type=type_)
    r["Content-Disposition"] = f'attachment; filename="{nom}"'
    return r


def rapport_pdf(titre, s, k, t, anomalies, audits):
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
    couleurs = {"bon": colors.HexColor("#047857"), "moyen": colors.HexColor("#B45309"), "mauvais": colors.HexColor("#B91C1C")}

    def tab(rows, widths, style_extra=()):
        tb = Table(rows, colWidths=widths, repeatRows=1)
        tb.setStyle(TableStyle([("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#C9D3E0")), ("BACKGROUND", (0, 0), (-1, 0), grey), ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
                                ("FONTSIZE", (0, 0), (-1, -1), 8.2), ("VALIGN", (0, 0), (-1, -1), "TOP"), *style_extra]))
        return tb

    rec, dep, bud = s["recettes"], s["depenses"], s["budget"]
    S = [Paragraph("LANEMA - Système financier intégré", b), Paragraph(titre, h1), Paragraph(f"Exercice {s['exercice'] or '—'} · édité le {date.today():%d/%m/%Y} · montants en FCFA", b), Spacer(1, 0.3 * cm),
         Paragraph("1. Indicateurs de performance", h2)]
    rows = [["Indicateur", "Valeur", "Commentaire"]] + [[x["libelle"], v(x), x["detail"]] for x in k]
    extra = [("TEXTCOLOR", (1, i + 1), (1, i + 1), couleurs[x["statut"]]) for i, x in enumerate(k) if x["statut"] in couleurs]
    S.append(tab(rows, [6.5 * cm, 2.5 * cm, 8.5 * cm], extra))
    S += [Paragraph("2. Exécution budgétaire de l'exercice", h2),
          tab([["Crédits", "Engagé", "Liquidé", "Payé", "Disponible", "Taux d'engagement"], [f(bud["credit"]), f(bud["engage"]), f(bud["liquide"]), f(bud["paye"]), f(bud["disponible"]), f"{bud['taux_engagement'] or 0} %"]], [2.9 * cm] * 6),
          Paragraph("3. Recettes et dépenses de la période", h2),
          tab([["Recettes émises", "Encaissées", "Recouvrement", "Dépenses liquidées", "Payées", "Masse salariale"],
               [f(rec["emis"]), f(rec["encaisse"]), f"{rec['taux_recouvrement'] or 0} %", f(dep["liquide"]), f(dep["paye"]), f(s["masse_salariale"])]], [2.9 * cm] * 6),
          Paragraph("4. Trésorerie, créances et dettes", h2),
          tab([["Trésorerie disponible", "Créances à recouvrer", "dont échues", "Dettes fournisseurs (liquidé non payé)"],
               [f(s["tresorerie"]), f(s["creances"]["total"] if s["creances"] else None), f(s["creances"]["echu"] if s["creances"] else None), f(s["dettes"])]], [4.3 * cm] * 4),
          Paragraph("5. Tendances sur 12 mois", h2),
          tab([["Mois", "Recettes", "Encaissements", "Dépenses", "Paiements", "Masse salariale"]] + [[m["libelle"], f(m["recettes"]), f(m["encaissements"]), f(m["depenses"]), f(m["paiements"]), f(m["masse_salariale"])]
                                                                                                    for m in t["mois"]], [2.2 * cm, 3 * cm, 3 * cm, 3 * cm, 3 * cm, 3 * cm]),
          Paragraph("6. Audit et contrôle interne", h2),
          Paragraph(f"{audits['audits_en_cours']} audit(s) en cours · {audits['recommandations']} recommandation(s) dont {audits['closes']} close(s) "
                    f"({audits['taux_mise_en_oeuvre'] or 0} %) · {audits['echues']} échue(s) · {audits['haute_ouvertes']} de criticité haute non close(s).", b),
          Paragraph(f"7. Anomalies détectées non traitées ({len(anomalies)})", h2)]
    if anomalies:
        S.append(tab([["Règle", "Anomalie", "Montant"]] + [[a["regle_libelle"][:45], Paragraph(a["titre"], b), f(a["montant"])] for a in anomalies[:40]], [5.5 * cm, 9.5 * cm, 2.5 * cm]))
    else:
        S.append(Paragraph("Aucune anomalie non traitée.", b))
    S.append(Spacer(1, 0.4 * cm))
    S.append(Paragraph("Les seuils d'appréciation des indicateurs et les règles de détection sont des hypothèses de travail à valider par la Direction générale, la DAAF et l'Agent comptable.", b))
    buf = io.BytesIO()
    SimpleDocTemplate(buf, pagesize=A4, leftMargin=1.6 * cm, rightMargin=1.6 * cm, topMargin=1.6 * cm, bottomMargin=1.6 * cm, title=titre).build(S)
    return buf.getvalue()


def rapport_xlsx(titre, s, k, t, anomalies):
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill

    wb = Workbook()

    def feuille(nom, entete, rows, premiere=False):
        ws = wb.active if premiere else wb.create_sheet()
        ws.title = nom
        ws.append(entete)
        for c in ws[1]:
            c.font = Font(bold=True, color="FFFFFF")
            c.fill = PatternFill("solid", fgColor="1F3A5F")
        for r in rows:
            ws.append([float(x) if isinstance(x, Decimal) else x for x in r])
        for i in range(len(entete)):
            ws.column_dimensions[chr(65 + i)].width = 24 if i else 42
        return ws

    feuille("Indicateurs", ["Indicateur", "Valeur", "Unité", "Appréciation", "Commentaire"], [[x["libelle"], x["valeur"], x["unite"], x["statut"], x["detail"]] for x in k], True)
    rec, dep, bud = s["recettes"], s["depenses"], s["budget"]
    feuille("Synthèse", ["Rubrique", "Montant"], [["Crédits budgétaires", bud["credit"]], ["Engagé", bud["engage"]], ["Liquidé (budget)", bud["liquide"]], ["Payé (budget)", bud["paye"]],
                                                   ["Recettes émises (période)", rec["emis"]], ["Encaissements (période)", rec["encaisse"]], ["Dépenses liquidées (période)", dep["liquide"]],
                                                   ["Paiements (période)", dep["paye"]], ["Masse salariale (exercice)", s["masse_salariale"]], ["Trésorerie disponible", s["tresorerie"]],
                                                   ["Créances à recouvrer", s["creances"]["total"] if s["creances"] else None], ["Dettes fournisseurs", s["dettes"]]])
    feuille("Tendances", ["Mois", "Recettes", "Encaissements", "Dépenses", "Paiements", "Masse salariale"], [[m["mois"], m["recettes"], m["encaissements"], m["depenses"], m["paiements"], m["masse_salariale"]] for m in t["mois"]])
    feuille("Anomalies", ["Règle", "Niveau", "Anomalie", "Détail", "Montant"], [[a["regle_libelle"], a["niveau"], a["titre"], a["detail"], a["montant"]] for a in anomalies])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()
