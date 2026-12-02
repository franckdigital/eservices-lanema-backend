"""Exports : reçu d'encaissement (PDF), titres et créances (Excel)."""
import io
from datetime import date


def recu_pdf(e):
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A5, landscape
    from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
    from reportlab.lib.units import cm
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

    f = lambda v: f"{float(v):,.0f} FCFA".replace(",", " ")
    t = e.titre
    ss = getSampleStyleSheet()
    gros = ParagraphStyle("g", parent=ss["Title"], fontSize=18, textColor=colors.HexColor("#1F3A5F"), spaceAfter=2)
    norm = ParagraphStyle("n", parent=ss["BodyText"], fontSize=10, leading=14)
    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=landscape(A5), leftMargin=1.4 * cm, rightMargin=1.4 * cm, topMargin=1.2 * cm, bottomMargin=1.2 * cm, title=f"Reçu {e.numero_recu}")
    reste = t.reste_a_encaisser
    donnees = [
        ["Reçu de", t.tiers.raison_sociale], ["Pour", t.libelle], ["Titre de recette", f"{t.numero} (montant {f(t.montant_net)})"],
        ["Mode de règlement", e.get_mode_display() + (f" - {e.reference}" if e.reference else "")], ["Montant encaissé", f(e.montant)],
        ["Reste à payer sur le titre", f(reste) if reste else "Titre soldé"],
    ]
    tab = Table([[Paragraph(f"<b>{a}</b>", norm), Paragraph(str(b), norm)] for a, b in donnees], colWidths=[5 * cm, 11.5 * cm])
    tab.setStyle(TableStyle([("LINEBELOW", (0, 0), (-1, -1), 0.3, colors.HexColor("#C9D3E0")), ("VALIGN", (0, 0), (-1, -1), "TOP"), ("TOPPADDING", (0, 0), (-1, -1), 4), ("BOTTOMPADDING", (0, 0), (-1, -1), 4)]))
    doc.build([
        Paragraph("LANEMA - Service financier", norm), Paragraph(f"REÇU N° {e.numero_recu}", gros),
        Paragraph(f"Établi le {e.date_encaissement:%d/%m/%Y}" + (" - acompte" if e.est_acompte else ""), norm), Spacer(1, 0.4 * cm), tab, Spacer(1, 1.0 * cm),
        Paragraph("Le comptable : ______________________", norm),
    ])
    return buf.getvalue()


def devis_pdf(d):
    """Devis au format PDF (toutes directions). Un devis non encore validé par la DAAF porte la mention « PROJET »."""
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
    from reportlab.lib.units import cm
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

    f = lambda v: f"{float(v):,.0f}".replace(",", " ")
    ss = getSampleStyleSheet()
    bleu = colors.HexColor("#1F3A5F")
    gros = ParagraphStyle("g", parent=ss["Title"], fontSize=17, textColor=bleu, alignment=0, spaceAfter=2)
    norm = ParagraphStyle("n", parent=ss["BodyText"], fontSize=9.5, leading=13)
    petit = ParagraphStyle("p", parent=norm, fontSize=8.5, leading=11, textColor=colors.HexColor("#475569"))
    droite = ParagraphStyle("d", parent=norm, alignment=2)
    projet = d.statut in ("BROUILLON", "EN_VALIDATION", "REJETE")
    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, leftMargin=1.6 * cm, rightMargin=1.6 * cm, topMargin=1.4 * cm, bottomMargin=1.6 * cm, title=f"Devis {d.numero or d.pk}")
    t = d.tiers
    client = "<br/>".join(x for x in [f"<b>{t.raison_sociale}</b>", t.adresse, " ".join(x for x in [t.ville, t.pays] if x), f"N° CC : {t.ncc}" if t.ncc else "",
                                      t.email, f"À l'attention de {t.contact_nom}" if t.contact_nom else ""] if x)
    entete = Table([[Paragraph(f"LANEMA<br/>{d.direction.nom}", norm), Paragraph(client, norm)]], colWidths=[8.5 * cm, 9.3 * cm])
    entete.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"), ("BOX", (1, 0), (1, 0), 0.5, colors.HexColor("#C9D3E0")), ("LEFTPADDING", (1, 0), (1, 0), 8),
                                ("TOPPADDING", (1, 0), (1, 0), 6), ("BOTTOMPADDING", (1, 0), (1, 0), 6)]))
    lignes = [["Désignation", "Qté", "P.U. HT", "Remise", "Montant HT"]]
    for l in d.lignes.all():
        lignes.append([Paragraph(l.libelle, norm), Paragraph(f"{l.quantite:g}", droite), Paragraph(f(l.prix_unitaire_ht), droite),
                       Paragraph(f"{l.remise_pct:g} %" if l.remise_pct else "", droite), Paragraph(f(l.montant_ht), droite)])
    tab = Table(lignes, colWidths=[8.6 * cm, 1.6 * cm, 2.7 * cm, 1.7 * cm, 3.2 * cm], repeatRows=1)
    tab.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, 0), bleu), ("TEXTCOLOR", (0, 0), (-1, 0), colors.white), ("FONTSIZE", (0, 0), (-1, 0), 9),
                             ("ALIGN", (1, 0), (-1, 0), "RIGHT"), ("LINEBELOW", (0, 1), (-1, -1), 0.3, colors.HexColor("#C9D3E0")), ("VALIGN", (0, 0), (-1, -1), "TOP")]))
    totaux = [["Total HT", f(d.montant_ht + d.montant_remise)]] if d.montant_remise else []
    if d.montant_remise:
        totaux.append(["Remise", "- " + f(d.montant_remise)])
    totaux += [["Montant HT", f(d.montant_ht)], ["TVA", f(d.montant_tva)], ["Montant TTC (FCFA)", f(d.montant_ttc)]]
    tot = Table(totaux, colWidths=[4.5 * cm, 3.2 * cm], hAlign="RIGHT")
    tot.setStyle(TableStyle([("ALIGN", (1, 0), (1, -1), "RIGHT"), ("FONTNAME", (0, -1), (-1, -1), "Helvetica-Bold"), ("LINEABOVE", (0, -1), (-1, -1), 0.8, bleu),
                             ("FONTSIZE", (0, 0), (-1, -1), 9.5)]))
    corps = [entete, Spacer(1, 0.6 * cm), Paragraph(("PROJET DE DEVIS" if projet else "DEVIS") + f" N° {d.numero or '-'}", gros),
             Paragraph(f"Date : {d.date_devis:%d/%m/%Y}" + (f" · valable jusqu'au {d.date_validite:%d/%m/%Y}" if d.date_validite else ""), norm),
             Paragraph(f"<b>Objet :</b> {d.objet}", norm), Spacer(1, 0.4 * cm), tab, Spacer(1, 0.3 * cm), tot]
    if d.notes:
        corps += [Spacer(1, 0.4 * cm), Paragraph(d.notes.replace("\n", "<br/>"), norm)]
    corps += [Spacer(1, 0.6 * cm), Paragraph("Montants en francs CFA. Le titre de recettes est émis après acceptation écrite du devis par le client.", petit)]
    if projet:
        corps.append(Paragraph("Document de travail : ce devis n'a pas encore été validé par la DAAF et n'engage pas le LANEMA.", petit))
    else:
        corps += [Spacer(1, 0.8 * cm), Paragraph("Bon pour accord (date, nom, signature et cachet du client) :", norm)]
    doc.build(corps)
    return buf.getvalue()


def _xlsx(titre, entetes, lignes, largeurs, colonnes_montant=()):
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
    for i in colonnes_montant:
        for row in ws.iter_rows(min_row=2, min_col=i, max_col=i):
            for c in row:
                c.number_format = "#,##0"
    for i, w in enumerate(largeurs, start=1):
        ws.column_dimensions[ws.cell(row=1, column=i).column_letter].width = w
    ws.freeze_panes = "A2"
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def titres_xlsx(titres):
    fl = lambda v: float(v) if v is not None else None
    return _xlsx("Titres de recettes", ["N°", "Source", "Client", "Direction", "Libellé", "Statut", "Émission", "Échéance", "HT", "TVA", "TTC", "Avoirs", "Encaissé", "Reste"],
                 [[t.numero, t.get_source_display(), t.tiers.raison_sociale, t.direction.nom, t.libelle, t.get_statut_display(), t.date_emission, t.date_echeance,
                   fl(t.montant_ht), fl(t.montant_tva), fl(t.montant_ttc), fl(t.montant_avoirs), fl(t.montant_encaisse), fl(t.reste_a_encaisser)] for t in titres],
                 [18, 20, 30, 32, 40, 24, 12, 12, 14, 14, 14, 14, 14, 14], (9, 10, 11, 12, 13, 14))


def creances_xlsx(titres, jour=None):
    jour = jour or date.today()
    return _xlsx("Créances", ["N°", "Client", "Libellé", "Statut", "Échéance", "Jours de retard", "Reste à encaisser", "Relances"],
                 [[t.numero, t.tiers.raison_sociale, t.libelle, t.get_statut_display(), t.date_echeance, max((jour - t.date_echeance).days, 0) if t.date_echeance else 0,
                   float(t.reste_a_encaisser), t.relances.count()] for t in titres], [18, 32, 40, 24, 12, 14, 18, 10], (7,))
