"""Rapport d'essai en grille (formulaire EN 001-PG 019) : page de garde, puis pages « RESULTATS D'ANALYSE » paramètres x échantillons,
avec l'en-tête du formulaire (code, dates, version, page n de N), les notes, la conclusion et le signataire."""
from io import BytesIO

from django.utils import timezone
from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER, TA_RIGHT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.platypus import BaseDocTemplate, Frame, KeepTogether, NextPageTemplate, PageBreak, PageTemplate, Paragraph, Spacer, Table, TableStyle

from qualite import circuit
from qualite.pdf_circuit import INK, W, _logo, _pied_adresse, _visas, esc, page_garde

BLEU_CLAIR = colors.HexColor("#dbeef4")
GRIS = colors.HexColor("#d9d9d9")
ROUGE = colors.HexColor("#d92d20")
HAUT_ENTETE = 20 * mm


def _st(nom, taille=7.2, gras=False, italique=False, align=None, couleur=INK):
    font = "Helvetica" + ("-BoldOblique" if gras and italique else "-Bold" if gras else "-Oblique" if italique else "")
    return ParagraphStyle(nom, fontName=font, fontSize=taille, leading=taille + 1.4, textColor=couleur, **({"alignment": align} if align is not None else {}))


ST = {"p": _st("p", 6.8), "pb": _st("pb", 6.8, gras=True), "ps": _st("ps", 5.9), "c": _st("c", 6.8, align=TA_CENTER), "cb": _st("cb", 6.8, gras=True, align=TA_CENTER),
      "ci": _st("ci", 6.8, italique=True, align=TA_CENTER), "titre": _st("titre", 14, True, align=TA_CENTER), "h": _st("h", 7.5, True, align=TA_CENTER),
      "note": _st("note", 7.5), "r": _st("r", 8, align=TA_RIGHT), "ri": _st("ri", 8.5, True, True, TA_RIGHT)}


def _P(t, s="p"):
    return Paragraph(str(t if t not in (None, "") else "&nbsp;"), ST[s])


def _date(d):
    return d.strftime("%d/%m/%Y") if d else ""


def _entete(modele, page, total):
    """En-tête du formulaire, imprimé en haut de chaque page de résultats."""
    t = Table([[_logo(), _P("RAPPORT<br/>D'ESSAI", "titre"), _P("CODE", "c"), _P("<i>DATE DE CREATION/ REVISION</i>", "c"), _P("<i>A REVISER LE</i>", "c"),
                _P("VERSION", "c"), _P("PAGE", "c")],
               ["", "", _P(esc(modele.code_document), "c"), _P(_date(modele.date_creation), "c"), _P(f"<i>{_date(modele.date_revision)}</i>", "c"),
                _P(esc(modele.version), "c"), _P(f"<b>{page} de {total}</b>", "c")]],
              colWidths=[44 * mm, 30 * mm, 22 * mm, 24 * mm, 20 * mm, 16 * mm, W - 156 * mm], rowHeights=[10 * mm, 8 * mm])
    t.setStyle(TableStyle([("GRID", (0, 0), (-1, -1), 0.8, INK), ("SPAN", (0, 0), (0, 1)), ("SPAN", (1, 0), (1, 1)), ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                           ("ALIGN", (0, 0), (0, 1), "CENTER")]))
    return t


def _bloc_echantillons(colonnes, n):
    rows = [[_P("<b>Référence (s)<br/>Echantillon(s)</b>", "p"), _P("<b>Descriptif Echantillon</b>", "c"), _P("<b>Date et Heure de début des Analyses</b>", "p")]]
    for c in colonnes:
        debut = timezone.localtime(c.date_debut_analyse).strftime("%d/%m/%Y à %HH%M") if c.date_debut_analyse else ""
        rows.append([_P(f"<b>{esc(c.reference)}</b>", "c"), Table([[_P(f"<b>{esc(c.descriptif)}</b>", "p"), _P(f"<b>{esc(c.localisation)}</b>", "p")]], colWidths=[52 * mm, 48 * mm],
                                                               style=[("LEFTPADDING", (0, 0), (-1, -1), 0), ("TOPPADDING", (0, 0), (-1, -1), 0), ("BOTTOMPADDING", (0, 0), (-1, -1), 0)]),
                     _P(f"<b>{debut}</b>", "c")])
    for _ in range(max(0, min(2, n) - len(colonnes))):
        rows.append(["", "", ""])
    t = Table(rows, colWidths=[40 * mm, 102 * mm, W - 142 * mm])
    style = [("GRID", (0, 0), (-1, -1), 0.6, INK), ("VALIGN", (0, 0), (-1, -1), "MIDDLE"), ("TOPPADDING", (0, 0), (-1, -1), 1.5), ("BOTTOMPADDING", (0, 0), (-1, -1), 1.5)]
    if not colonnes:
        style.append(("BACKGROUND", (0, 1), (-1, -1), BLEU_CLAIR))
    t.setStyle(TableStyle(style))
    return t


def _tableau(lignes, colonnes, n):
    largeur_ech = 15.5 * mm
    larg = [52 * mm, 17 * mm, 28 * mm] + [largeur_ech] * n
    larg.append(W - sum(larg))
    entete = [_P("<b>Paramètres</b>", "p"), _P("<b>Unités</b>", "c"), _P("<b>Référence<br/>Méthode</b>", "c"), _P("<b>Références Echantillons</b>", "c")] + [""] * (n - 1) + [_P("<b>Critères d'acceptation<super>(*)</super></b>", "p")]
    refs = ["", "", ""] + [_P(f"<b>{esc(c.reference)}</b>", "h") for c in colonnes] + [_P("<b>XXX</b>", "h")] * (n - len(colonnes)) + [""]
    rows, style = [entete, refs], [("GRID", (0, 0), (-1, -1), 0.5, INK), ("TOPPADDING", (0, 0), (-1, -1), 1), ("BOTTOMPADDING", (0, 0), (-1, -1), 1.2),
                                   ("LEFTPADDING", (0, 0), (-1, -1), 2.5), ("RIGHTPADDING", (0, 0), (-1, -1), 2.5), ("SPAN", (3, 0), (2 + n, 0)), ("SPAN", (0, 0), (0, 1)), ("SPAN", (1, 0), (1, 1)), ("SPAN", (2, 0), (2, 1)),
                                   ("SPAN", (3 + n, 0), (3 + n, 1)), ("VALIGN", (0, 0), (-1, -1), "MIDDLE")]
    for i, l in enumerate(lignes, start=2):
        lib = esc(l.libelle) + (" (**)" if l.accredite else "")
        rows.append([_P(f"<b>{lib}</b>" if l.accredite else lib, "ps" if l.secondaire else "p"), _P(esc(l.unite), "c"), _P(f"<b>{esc(l.methode)}</b>", "c")]
                    + [_cellule(l, c) for c in colonnes] + [""] * (n - len(colonnes)) + [_P(esc(l.critere_texte or "Pas de critère"), "c")])
        for j, c in enumerate(colonnes):
            cell = l.valeurs.get(str(c.pk), {})
            if cell.get("valeur") in (None, ""):
                style.append(("BACKGROUND", (3 + j, i), (3 + j, i), BLEU_CLAIR))
        for j in range(len(colonnes), n):
            style.append(("BACKGROUND", (3 + j, i), (3 + j, i), GRIS))
    t = Table(rows, colWidths=larg, repeatRows=2)
    t.setStyle(TableStyle(style))
    return t


def _cellule(l, c):
    cell = l.valeurs.get(str(c.pk), {})
    v = cell.get("valeur")
    if v in (None, ""):
        return ""
    texte = esc(v)
    if cell.get("conforme") is False:
        return _P(f"<font color='#d92d20'>{texte}</font>", "ci" if l.secondaire else "c")
    return _P(texte, "ci" if l.secondaire else "c")


def _fin(releve, colonnes, data):
    flow = [Spacer(1, 1.5 * mm)]
    if releve.reference_criteres:
        flow.append(_P(f"<b>(*) {esc(releve.reference_criteres)}</b>", "note"))
    for n in (releve.notes or "").splitlines():
        if n.strip():
            flow.append(_P(esc(n.strip()), "note"))
    flow += [Spacer(1, 3 * mm), _P("<b><u>Conclusion</u></b>", "note")]
    if releve.conclusion_generale:
        flow.append(_P(esc(releve.conclusion_generale), "note"))
    lignes = [[_P(f"l'échantillon référencé <b>{esc(c.reference)}</b>", "note"), _P(esc(c.conclusion), "note")] for c in colonnes]
    if lignes:
        t = Table(lignes, colWidths=[60 * mm, W - 60 * mm])
        t.setStyle(TableStyle([("BACKGROUND", (1, 0), (1, -1), BLEU_CLAIR), ("VALIGN", (0, 0), (-1, -1), "TOP")]))
        flow += [Spacer(1, 2 * mm), t]
    flow += _visas(data.get("validation"))
    signature = []
    if releve.signataire_utilisateur_id:
        from labo_fiches.exports import image_signature

        img = image_signature(releve.signataire_utilisateur, 40 * mm, 15 * mm)
        if img:
            img.hAlign = "RIGHT"
            signature = [img]
    flow.append(KeepTogether([Spacer(1, 5 * mm), _P(esc(releve.signataire_fonction or "Responsable Technique"), "ri"), Spacer(1, 2 * mm)] + signature
                             + [Spacer(1, 2 * mm if signature else 8 * mm), _P(esc(releve.signataire_nom), "r"), Spacer(1, 1 * mm),
                                _P("<i>--------------------------------- fin du Rapport d'Essais</i>", "c")]))
    return flow


def _construire(data, releve, total):
    buf = BytesIO()
    modele = releve.modele
    marge_haut_grille = 12 * mm + HAUT_ENTETE + 3 * mm

    def pied_garde(canvas, doc):
        _pied_adresse(canvas, doc, "Avant utilisation d'un document, assurez-vous de sa validité")
        canvas.saveState()
        canvas.setFont("Helvetica", 7)
        canvas.drawRightString(A4[0] - 15 * mm, 26 * mm, f"Page {doc.page} de {total}")
        canvas.restoreState()

    def pied_grille(canvas, doc):
        pied_garde(canvas, doc)
        t = _entete(modele, doc.page, total)
        _, h = t.wrapOn(canvas, W, HAUT_ENTETE)
        t.drawOn(canvas, 15 * mm, A4[1] - 12 * mm - h)

    doc = BaseDocTemplate(buf, pagesize=A4, leftMargin=15 * mm, rightMargin=15 * mm, topMargin=12 * mm, bottomMargin=28 * mm, title=f"Rapport d'essai {data['reference']}")
    doc.addPageTemplates([
        PageTemplate(id="garde", frames=[Frame(15 * mm, 28 * mm, W, A4[1] - 12 * mm - 28 * mm, id="f1", leftPadding=0, rightPadding=0)], onPage=pied_garde),
        PageTemplate(id="grille", frames=[Frame(15 * mm, 28 * mm, W, A4[1] - marge_haut_grille - 28 * mm, id="f2", leftPadding=0, rightPadding=0)], onPage=pied_grille)])
    flow = page_garde(data, total) + [NextPageTemplate("grille"), PageBreak()]
    n = releve.modele.colonnes_par_page or 4
    colonnes = list(releve.colonnes.all())
    lignes = list(releve.lignes.all())
    paquets = [colonnes[i:i + n] for i in range(0, len(colonnes), n)] or [[]]
    for k, paquet in enumerate(paquets):
        flow += [_bloc_echantillons(paquet, n), Spacer(1, 1 * mm), _P("RESULTATS D'ANALYSE", "titre"), Spacer(1, 1 * mm), _tableau(lignes, paquet, n)]
        if k < len(paquets) - 1:
            flow.append(PageBreak())
    flow += _fin(releve, colonnes, data)
    doc.build(flow)
    return buf.getvalue(), doc.page


def rapport_grille_pdf(rapport, releve):
    data = circuit.rapport_data(rapport)
    total = 2
    for _ in range(3):  # la page de garde et l'en-tête indiquent le nombre total de pages
        contenu, pages = _construire(data, releve, total)
        if pages == total:
            break
        total = pages
    return contenu


def apercu_pdf(releve):
    """Aperçu du rapport à partir du relevé, avant l'édition de la page de garde par la réception."""
    from qualite.models import RapportEssaiLabo

    rapport = RapportEssaiLabo.objects.filter(fiche=releve.suivi.fiche, laboratoire=releve.suivi.laboratoire).first() \
        or RapportEssaiLabo(fiche=releve.suivi.fiche, laboratoire=releve.suivi.laboratoire)
    return rapport_grille_pdf(rapport, releve)
