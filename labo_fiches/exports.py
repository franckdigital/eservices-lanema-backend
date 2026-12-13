"""Téléchargement des fiches de traitement des calculs : PDF vierge (fiche de paillasse à imprimer), PDF rempli, Excel."""
import io

from django.utils import timezone
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import cm
from reportlab.platypus import KeepTogether, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from .services import champs

NAVY = colors.HexColor("#1F3A5F"); GRIS = colors.HexColor("#F1F4F8"); LIGNE = colors.HexColor("#9AA8BA")
_ss = getSampleStyleSheet()
TITRE = ParagraphStyle("T", parent=_ss["Title"], fontName="Helvetica-Bold", fontSize=14, leading=17, textColor=NAVY, spaceAfter=2)
H2 = ParagraphStyle("H2", parent=_ss["Heading2"], fontName="Helvetica-Bold", fontSize=11, leading=14, textColor=NAVY, spaceBefore=8, spaceAfter=3)
H3 = ParagraphStyle("H3", parent=_ss["Heading3"], fontName="Helvetica-Bold", fontSize=9.5, leading=12, spaceBefore=4, spaceAfter=2)
C = ParagraphStyle("C", parent=_ss["BodyText"], fontName="Helvetica", fontSize=8.5, leading=10.5, spaceAfter=0)
CB = ParagraphStyle("CB", parent=C, fontName="Helvetica-Bold")
CM = ParagraphStyle("CM", parent=C, fontName="Courier", fontSize=7.8, leading=9.5)
PETIT = ParagraphStyle("P", parent=C, fontSize=7.5, leading=9, textColor=colors.HexColor("#555555"))
LARGEUR = 18 * cm


def _p(t, style=C):
    return Paragraph(str(t if t not in (None, "") else "").replace("&", "&amp;").replace("<", "&lt;"), style)


def _tab(rows, widths, entete=True, hauteur=None):
    t = Table(rows, colWidths=widths, repeatRows=1 if entete else 0, rowHeights=hauteur)
    st = [("GRID", (0, 0), (-1, -1), 0.4, LIGNE), ("VALIGN", (0, 0), (-1, -1), "MIDDLE"), ("LEFTPADDING", (0, 0), (-1, -1), 4), ("RIGHTPADDING", (0, 0), (-1, -1), 4),
          ("TOPPADDING", (0, 0), (-1, -1), 2), ("BOTTOMPADDING", (0, 0), (-1, -1), 2)]
    if entete:
        st.append(("BACKGROUND", (0, 0), (-1, 0), GRIS))
    t.setStyle(TableStyle(st))
    return t


def _client(e):
    d = getattr(e, "demande", None) if e else None
    if not d:
        return ""
    profil = getattr(d.client, "client_profile", None)
    return getattr(profil, "raison_sociale", "") or d.client.get_full_name() or d.client.username


def _moyen(c, v):
    from labo_qualite.moyens import lire_reactif
    from metrologie.models import Equipement
    from stock.models import Lot

    if v in (None, "", {}):
        return ""
    if c["type"] == "EQUIPEMENT":
        eq = Equipement.objects.filter(pk=v).first()
        return f"{eq.code} - {eq.designation}" if eq else f"n° {v}"
    lot_id, q = lire_reactif(v)
    lot = Lot.objects.filter(pk=lot_id).select_related("article").first() if lot_id else None
    txt = f"{lot.article.designation}, lot {lot.numero_lot}" if lot else f"lot n° {lot_id}"
    return txt + (f" - {q} {lot.unite if lot else ''}" if q else "")


def _bloc(numero, version, fiche, vierge):
    """Éléments PDF d'un bloc de calcul (une fiche technique)."""
    g = version.gabarit
    valeurs = {} if vierge or fiche is None else fiche.valeurs
    calculs = {} if vierge or fiche is None else fiche.calculs
    out = []
    methode = (fiche.analyse.methode if fiche and fiche.analyse_id and fiche.analyse.methode_id else None) or g.methode
    entete = f"{numero}. {g.titre}"
    out.append(Paragraph(entete.replace("&", "&amp;"), H2))
    infos = [f"Fiche {g.code} version {version.numero}"]
    if methode:
        infos.append(f"Méthode {methode.code} - {methode.intitule}")
    if fiche is not None and not vierge:
        infos.append(f"N° {fiche.numero} - {fiche.get_statut_display()}")
    out.append(_p(" · ".join(infos), PETIT))
    for s in version.structure.get("sections", []):
        out.append(Paragraph(s["titre"].replace("&", "&amp;"), H3))
        simples = []
        for c in s["champs"]:
            v = valeurs.get(c["code"])
            lib = c["libelle"] + (f" ({c['unite']})" if c.get("unite") else "") + (" *" if c.get("obligatoire") else "")
            if c["type"] == "TABLEAU":
                if simples:
                    out.append(_tab(simples, [8 * cm, 10 * cm], entete=False))
                    simples = []
                cols = c["colonnes"]
                lignes = v if isinstance(v, list) and v else [{} for _ in range(c.get("lignes") or 3)]
                if vierge:
                    lignes = [{} for _ in range(max(c.get("lignes") or 3, 3))]
                rows = [[_p("N°", CB)] + [_p(col["libelle"] + (f" ({col['unite']})" if col.get("unite") else ""), CB) for col in cols]]
                rows += [[_p(i + 1)] + [_p(l.get(col["code"], "")) for col in cols] for i, l in enumerate(lignes)]
                w = (LARGEUR - 1.2 * cm) / len(cols)
                out.append(_p(lib, CB))
                out.append(_tab(rows, [1.2 * cm] + [w] * len(cols), hauteur=[None] + [0.62 * cm] * len(lignes)))
            elif c["type"] == "CALCUL":
                k = calculs.get(c["code"], {})
                valeur = "" if vierge else (k.get("valeur") or (f"non calculé : {k.get('erreur')}" if k.get("erreur") else ""))
                simples.append([_p(lib, CB), Paragraph(f"<font name='Courier' size='7.8'>= {c['formule'].replace('&', '&amp;').replace('<', '&lt;')}</font><br/><b>{valeur or '&nbsp;'}</b>"
                                                       + (f" <font size='7'>(valeur brute {_court(k.get('brut'))})</font>" if not vierge and k.get("brut") and k.get("brut") != k.get("valeur") else ""), C)])
            elif c["type"] in ("EQUIPEMENT", "REACTIF"):
                simples.append([_p(lib), _p(_moyen(c, v) if not vierge else "")])
            elif c["type"] == "FICHIER":
                noms = ", ".join(p.nom_original for p in fiche.pieces.filter(champ=c["code"])) if fiche is not None and not vierge else ""
                simples.append([_p(lib), _p(noms)])
            elif c["type"] == "CASE":
                simples.append([_p(lib), _p("[  ] Oui    [  ] Non" if vierge else ("Oui" if v else "Non"))])
            elif c["type"] == "CHOIX":
                simples.append([_p(lib), _p("  ".join(f"[  ] {x}" for x in c["choix"]) if vierge else (v or ""))])
            else:
                simples.append([_p(lib), _p("" if vierge else v)])
        if simples:
            out.append(_tab(simples, [8 * cm, 10 * cm], entete=False, hauteur=[0.7 * cm if vierge else None] * len(simples)))
    if fiche is not None and not vierge and fiche.conformites:
        rows = [[_p(x, CB) for x in ("Paramètre", "Résultat", "Unité", "Spécification", "Conformité")]]
        for r in fiche.conformites.values():
            conf = "Conforme" if r.get("conforme") is True else ("Non conforme" if r.get("conforme") is False else "-")
            rows.append([_p(r["libelle"]), _p(f"{r['valeur'] or '-'} {r.get('remarque') or ''}".strip()), _p(r.get("unite")), _p(r.get("specification") or "Aucune limite"), _p(conf)])
        out.append(Paragraph("Résultats", H3))
        out.append(_tab(rows, [4 * cm, 3 * cm, 2.2 * cm, 6 * cm, 2.8 * cm]))
    if fiche is not None and not vierge and fiche.anomalies:
        out.append(Paragraph("Contrôles", H3))
        for a in fiche.anomalies:
            out.append(_p(("Erreur : " if a["niveau"] == "ERREUR" else "Alerte : ") + a["message"], PETIT))
    if fiche is not None and not vierge and fiche.observations:
        out.append(Paragraph("Observations", H3))
        out.append(_p(fiche.observations))
    if vierge:
        out.append(Paragraph("Observations", H3))
        out.append(_tab([[""]], [LARGEUR], entete=False, hauteur=[1.6 * cm]))
    return out


def image_signature(user, largeur=3.6 * cm, hauteur=1.4 * cm):
    """Signature scannée de l'agent (Mon profil), prête pour un PDF ; None si absente ou illisible."""
    from reportlab.platypus import Image

    img = getattr(getattr(user, "client_profile", None), "signature_image", None) if user else None
    if not img:
        return None
    try:
        im = Image(img.path, width=largeur, height=hauteur, kind="proportional")
        im.hAlign = "LEFT"
        return im
    except Exception:  # noqa: BLE001 - une signature illisible ne bloque pas le document
        return None


def _cellule_signature(titre, user, date, vierge):
    lignes = [[_p(titre, CB)], [_p(f"Nom : {'' if vierge or not user else (user.get_full_name() or user.username)}")],
              [_p(f"Date : {'' if vierge or not date else timezone.localtime(date).strftime('%d/%m/%Y %H:%M')}")]]
    img = None if vierge else image_signature(user)
    lignes.append([img if img else _p("Signature :")])
    t = Table(lignes, colWidths=[LARGEUR / 2 - 0.2 * cm], rowHeights=[None, 0.6 * cm, 0.6 * cm, 1.6 * cm])
    t.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "MIDDLE"), ("LEFTPADDING", (0, 0), (-1, -1), 2)]))
    return t


def _signatures(t, vierge=False):
    """Réalisé par : le technicien qui a soumis les paramètres (date de la dernière soumission, signature scannée).
    Vérifié par : le chef de service, une fois les résultats vérifiés dans le circuit de validation."""
    tech, date_tech, chef, date_chef = None, None, None, None
    if t is not None and not vierge:
        soumises = [f for f in t.fiches.exclude(statut="ANNULEE") if f.soumise_le]
        if soumises:
            derniere = max(soumises, key=lambda f: f.soumise_le)
            tech, date_tech = derniere.soumise_par, derniere.soumise_le
        if t.fiche_travaux_id and t.service_id:
            from labo_circuit.models import ValidationResultats

            v = ValidationResultats.objects.filter(suivi__fiche_id=t.fiche_travaux_id, suivi__laboratoire_id=t.service_id, verifie_le__isnull=False).first()
            if v:
                chef, date_chef = v.verifie_par, v.verifie_le
    tab = Table([[_cellule_signature("Réalisé par (technicien)", tech, date_tech, vierge), _cellule_signature("Vérifié par (chef de service)", chef, date_chef, vierge)]],
                colWidths=[LARGEUR / 2] * 2)
    tab.setStyle(TableStyle([("BOX", (0, 0), (0, 0), 0.4, LIGNE), ("BOX", (1, 0), (1, 0), 0.4, LIGNE), ("VALIGN", (0, 0), (-1, -1), "TOP")]))
    return KeepTogether([Spacer(1, 0.4 * cm), tab])


def pdf(traitement=None, vierge=False, version=None, fiche_ids=None):
    """PDF de la fiche de traitement (tous ses blocs, ou ceux de `fiche_ids`), ou fiche vierge d'une version de gabarit."""
    buf = io.BytesIO()
    titre_doc = traitement.numero if traitement else f"{version.gabarit.code} v{version.numero}"

    def pied(c, d):
        c.saveState(); c.setFont("Helvetica", 7.5); c.setFillColor(colors.HexColor("#666666"))
        c.drawString(1.5 * cm, 1 * cm, f"LANEMA - Laboratoire d'analyse - Fiche de traitement des calculs {titre_doc}" + (" (vierge)" if vierge else ""))
        c.drawRightString(A4[0] - 1.5 * cm, 1 * cm, f"Page {d.page}")
        c.restoreState()

    doc = SimpleDocTemplate(buf, pagesize=A4, leftMargin=1.5 * cm, rightMargin=1.5 * cm, topMargin=1.4 * cm, bottomMargin=1.6 * cm, title=f"Fiche de traitement {titre_doc}")
    S = [Paragraph("LANEMA - Laboratoire d'analyse", PETIT), Paragraph("Fiche de traitement des calculs" + (" - fiche de paillasse à remplir" if vierge else ""), TITRE)]
    if traitement:
        e = traitement.echantillon
        info = [[_p("N° de traitement", CB), _p(traitement.numero), _p("Échantillon", CB), _p(f"{e.code_echantillon} - {e.designation}")],
                [_p("Client", CB), _p(_client(e)), _p("Fiche d'exécution", CB), _p(traitement.fiche_travaux.numero if traitement.fiche_travaux_id else "")],
                [_p("Service", CB), _p(traitement.service.nom if traitement.service_id else ""), _p("Technicien", CB), _p(traitement.technicien.get_full_name() if traitement.technicien_id else "")],
                [_p("Date", CB), _p("" if vierge else timezone.localtime(traitement.created_at).strftime("%d/%m/%Y")), _p("Lot / provenance", CB), _p(" / ".join(x for x in (e.numero_lot, e.lieu_prelevement) if x))]]
        S.append(_tab(info, [3.2 * cm, 5.8 * cm, 3.2 * cm, 5.8 * cm], entete=False))
        scans = list(traitement.pieces.filter(type_piece="PAILLASSE"))
        if scans and not vierge:
            S.append(_p("Fiche(s) de paillasse scannée(s) : " + ", ".join(f"{p.nom_original} ({timezone.localtime(p.created_at):%d/%m/%Y})" for p in scans), PETIT))
        fiches = traitement.fiches.exclude(statut="ANNULEE").select_related("version__gabarit__methode", "analyse__methode").order_by("id")
        if fiche_ids:
            fiches = fiches.filter(pk__in=fiche_ids)
        blocs = [(f.version, f) for f in fiches]
    else:
        S.append(_tab([[_p("Échantillon", CB), _p(""), _p("Date", CB), _p("")], [_p("Client", CB), _p(""), _p("Technicien", CB), _p("")]],
                      [3.2 * cm, 5.8 * cm, 3.2 * cm, 5.8 * cm], entete=False, hauteur=[0.7 * cm] * 2))
        blocs = [(version, None)]
    for i, (v, f) in enumerate(blocs, 1):
        S += _bloc(i, v, f, vierge)
    if not blocs:
        S.append(_p("Aucun paramètre dans cette fiche de traitement."))
    S.append(_signatures(traitement, vierge))
    doc.build(S, onFirstPage=pied, onLaterPages=pied)
    return buf.getvalue()


def excel(traitement):
    """Classeur de la fiche de traitement : synthèse des résultats puis une feuille par paramètre (valeurs brutes, calculs, formule utilisée)."""
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill

    gras, fond = Font(bold=True), PatternFill("solid", fgColor="E8EEF5")
    wb = Workbook()
    ws = wb.active
    ws.title = "Synthèse"
    e = traitement.echantillon
    for ligne in (("Fiche de traitement des calculs", traitement.numero), ("Échantillon", f"{e.code_echantillon} - {e.designation}"), ("Client", _client(e)),
                  ("Fiche d'exécution", traitement.fiche_travaux.numero if traitement.fiche_travaux_id else ""), ("Service", traitement.service.nom if traitement.service_id else ""),
                  ("Technicien", traitement.technicien.get_full_name() if traitement.technicien_id else ""), ("Exporté le", timezone.localtime().strftime("%d/%m/%Y %H:%M"))):
        ws.append(ligne)
        ws.cell(ws.max_row, 1).font = gras
    ws.append([])
    ws.append(["Paramètre", "Résultat", "Unité", "Spécification", "Conformité", "Fiche", "Statut"])
    for c in ws[ws.max_row]:
        c.font, c.fill = gras, fond
    fiches = list(traitement.fiches.exclude(statut="ANNULEE").select_related("version__gabarit").order_by("id"))
    for f in fiches:
        for r in f.conformites.values():
            conf = "Conforme" if r.get("conforme") is True else ("Non conforme" if r.get("conforme") is False else "")
            ws.append([r["libelle"], f"{r['valeur'] or ''} {r.get('remarque') or ''}".strip(), r.get("unite"), r.get("specification"), conf, f.numero, f.get_statut_display()])
    noms = set()
    for i, f in enumerate(fiches, 1):
        nom = f"{i} {f.version.gabarit.code}"[:31].replace("/", "-")
        while nom in noms:
            nom = nom[:29] + f"_{i}"
        noms.add(nom)
        fs = wb.create_sheet(nom)
        fs.append([f.version.gabarit.titre, f"version {f.version.numero}", f.numero])
        fs.cell(1, 1).font = Font(bold=True, size=12)
        fs.append([])
        for s in f.version.structure.get("sections", []):
            fs.append([s["titre"]])
            fs.cell(fs.max_row, 1).font = gras
            for c in s["champs"]:
                v = f.valeurs.get(c["code"])
                if c["type"] == "TABLEAU":
                    fs.append([c["libelle"]] + [col["libelle"] + (f" ({col['unite']})" if col.get("unite") else "") for col in c["colonnes"]])
                    for cell in fs[fs.max_row]:
                        cell.font, cell.fill = gras, fond
                    for n, l in enumerate(v if isinstance(v, list) else [], 1):
                        fs.append([n] + [_nombre(l.get(col["code"])) if col["type"] == "NOMBRE" else l.get(col["code"]) for col in c["colonnes"]])
                elif c["type"] == "CALCUL":
                    k = f.calculs.get(c["code"], {})
                    fs.append([c["libelle"], _nombre(k.get("valeur")), c.get("unite") or "", f"= {c['formule']}", f"brut : {k.get('brut') or ''}", k.get("erreur") or ""])
                elif c["type"] in ("EQUIPEMENT", "REACTIF"):
                    fs.append([c["libelle"], _moyen(c, v)])
                elif c["type"] == "NOMBRE":
                    fs.append([c["libelle"], _nombre(v), c.get("unite") or ""])
                elif c["type"] != "FICHIER":
                    fs.append([c["libelle"], ("Oui" if v else "Non") if c["type"] == "CASE" else (v or ""), c.get("unite") or ""])
            fs.append([])
        if f.anomalies:
            fs.append(["Contrôles"])
            fs.cell(fs.max_row, 1).font = gras
            for a in f.anomalies:
                fs.append([a["niveau"], a["message"]])
        fs.column_dimensions["A"].width = 38
        for col in "BCDEF":
            fs.column_dimensions[col].width = 20
    ws.column_dimensions["A"].width = 32
    for col in "BCDEFG":
        ws.column_dimensions[col].width = 22
    for row in ws.iter_rows(min_row=1, max_row=7):
        row[1].alignment = Alignment(wrap_text=True)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _nombre(v):
    """Valeur numérique pour Excel (les calculs restent ceux du LANEMA : aucune formule n'est écrite dans le classeur)."""
    if v in (None, ""):
        return None
    try:
        x = float(str(v).replace(",", "."))
        return int(x) if x.is_integer() and "." not in str(v) else x
    except ValueError:
        return v


def _court(brut, decimales=6):
    """Valeur brute affichée sur la fiche : au plus 6 décimales (la valeur complète reste enregistrée et exportée dans Excel)."""
    try:
        from decimal import ROUND_HALF_UP, Decimal

        d = Decimal(str(brut))
        return format(d.quantize(Decimal(1).scaleb(-decimales), rounding=ROUND_HALF_UP).normalize(), "f") if d.as_tuple().exponent < -decimales else brut
    except Exception:  # noqa: BLE001 - affichage seulement
        return brut
