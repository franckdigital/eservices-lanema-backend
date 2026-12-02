"""DFIR - Lot 12 : rapports de période (mensuel, trimestriel, semestriel, annuel) par direction, service, activité ou projet, en PDF et Excel.
Le format Word viendra avec l'ajout de la bibliothèque correspondante au projet."""
import io

from django.utils import timezone
from rest_framework.exceptions import ValidationError

from dfir_socle import ged as dfir_ged

from . import kpis, services

PORTEES = ("direction", "service", "activite", "projet")
FORMAT_UNITE = {"nb": "", "%": " %", "FCFA": " FCFA", "j": " jours", "h": " h", "note": " / 5"}


def _fmt(valeur, unite):
    if valeur is None:
        return "n.d."
    v = f"{valeur:,.2f}".rstrip("0").rstrip(".") if isinstance(valeur, float) and valeur != int(valeur) else f"{int(valeur):,}"
    return v.replace(",", " ") + FORMAT_UNITE.get(unite, "")


def activites_periode(debut, fin, categories):
    from dfir_assistance.models import MissionAssistance
    from dfir_formations.models import SessionFormation
    from dfir_innovation.models import ProjetInnovation
    from dfir_recherche.models import ProjetRecherche

    out = []
    if set(categories) & {"FORMATIONS", "PARTICIPANTS", "INTERVENANTS", "RESSOURCES", "QUALITE", "FINANCES"}:
        for s in SessionFormation.objects.filter(date_debut__date__range=(debut, fin)).select_related("formation").order_by("date_debut"):
            out.append(("Session de formation", f"{s.formation.titre} ({s.code or s.pk})", s.get_statut_display(), s.date_debut.date()))
    if "ASSISTANCE" in categories:
        for m in MissionAssistance.objects.filter(date_demande__date__range=(debut, fin)).select_related("entreprise").order_by("date_demande"):
            out.append(("Mission d'assistance", f"{m.reference} · {m.objet or m.entreprise.nom}", m.get_statut_display(), m.date_demande.date()))
    if "RECHERCHE" in categories:
        for p in ProjetRecherche.objects.filter(date_debut__date__range=(debut, fin)).order_by("date_debut"):
            out.append(("Projet de recherche ou étude", f"{p.reference} · {p.titre}", p.get_statut_display(), p.date_debut.date()))
    if "INNOVATION" in categories:
        for p in ProjetInnovation.objects.filter(date_lancement__date__range=(debut, fin)).order_by("date_lancement"):
            out.append(("Projet d'innovation", f"{p.reference} · {p.titre}", p.get_statut_display(), p.date_lancement.date()))
    return out


def _fiche_projet(cible):
    from dfir_finance import services as fin

    try:
        code, pk = cible.split(":")
        o = fin.activite(code, int(pk))
    except (ValueError, AttributeError):
        raise ValidationError({"cible": "Projet attendu sous la forme type:identifiant (ex. mission:12)."})
    s = fin.synthese(code, o, detail=True)
    from core.models import Document

    docs = Document.objects.filter(est_supprime=False, content_type=dfir_ged.dossier_ct(code), object_id=o.pk).count()
    return {"libelle": s["libelle"], "type": s["type_libelle"], "synthese": s, "documents": docs}


def construire(user, periodicite, annee, numero=None, portee="direction", cible=None):
    """Assemble le contenu d'un rapport ; les droits de consultation sont ceux du tableau de bord (fonctions DFIR ou Direction générale)."""
    services.exiger_lecture(user)
    if portee not in PORTEES:
        raise ValidationError({"portee": "Portée inconnue (direction, service, activite, projet)."})
    debut, fin, libelle_periode = services.periode(periodicite, annee, numero)
    tous = [c for c, _ in kpis.CATEGORIES]
    cats, portee_lib, projet = tous, "Ensemble de la DFIR", None
    if portee == "service":
        if cible not in services.SERVICES:
            raise ValidationError({"cible": "Service inconnu : " + ", ".join(services.SERVICES)})
        cats, portee_lib = services.SERVICES[cible], cible
    elif portee == "activite":
        if cible not in tous:
            raise ValidationError({"cible": "Activité inconnue : " + ", ".join(tous)})
        cats, portee_lib = [cible], kpis.LIBELLE_CATEGORIE[cible]
    elif portee == "projet":
        projet = _fiche_projet(cible)
        cats, portee_lib = [], projet["libelle"]
    res = kpis.calculer(annee=debut.year, debut=debut, fin=fin) if cats else {"indicateurs": []}
    ind = [i for i in res["indicateurs"] if i["categorie"] in cats]
    codes = {i["code"] for i in ind}
    objectifs = [o for o in services.suivi_objectifs(debut.year, res["indicateurs"] or None) if o["indicateur"] in codes] if cats else []
    return {"titre": f"Rapport {periodicite} : {libelle_periode}", "periode": libelle_periode, "periodicite": periodicite, "debut": debut, "fin": fin, "portee": portee, "portee_libelle": portee_lib,
            "annuel_note": periodicite != "annuel" and any(i["annuel"] for i in ind), "indicateurs": ind, "objectifs": objectifs, "activites": activites_periode(debut, fin, cats) if cats else [],
            "projet": projet}


STATUTS = {"ATTEINT": "Atteint", "EN_BONNE_VOIE": "En bonne voie", "A_RISQUE": "À risque", "NON_ATTEINT": "Non atteint", "A_VENIR": "À venir", "NON_CALCULE": "Non calculé"}


def pdf(r):
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
    from reportlab.lib.units import cm
    from reportlab.platypus import PageBreak, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

    ss = getSampleStyleSheet()
    bleu = colors.HexColor("#1F3A5F")
    h1 = ParagraphStyle("h1", parent=ss["Title"], fontSize=18, textColor=bleu, alignment=0, spaceAfter=2)
    h2 = ParagraphStyle("h2", parent=ss["Heading2"], fontSize=12.5, textColor=bleu, spaceBefore=12, spaceAfter=4)
    n = ParagraphStyle("n", parent=ss["BodyText"], fontSize=9.5, leading=12.5)
    pt = ParagraphStyle("p", parent=n, fontSize=8.5, leading=11, textColor=colors.HexColor("#475569"))
    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, leftMargin=1.7 * cm, rightMargin=1.7 * cm, topMargin=1.5 * cm, bottomMargin=1.6 * cm, title=r["titre"])

    def tableau(lignes, largeurs, entete=True):
        t = Table(lignes, colWidths=largeurs, repeatRows=1 if entete else 0)
        style = [("FONTSIZE", (0, 0), (-1, -1), 8.7), ("VALIGN", (0, 0), (-1, -1), "TOP"), ("LINEBELOW", (0, 0), (-1, -1), 0.3, colors.HexColor("#C9D3E0")),
                 ("TOPPADDING", (0, 0), (-1, -1), 3), ("BOTTOMPADDING", (0, 0), (-1, -1), 3)]
        if entete:
            style += [("BACKGROUND", (0, 0), (-1, 0), bleu), ("TEXTCOLOR", (0, 0), (-1, 0), colors.white)]
        t.setStyle(TableStyle(style))
        return t

    P = lambda t: Paragraph(str(t), n)  # noqa: E731
    corps = [Paragraph("LANEMA · Direction de la Formation, de l'Innovation et de la Recherche", pt), Paragraph(r["titre"], h1),
             Paragraph(f"Portée : {r['portee_libelle']} · du {r['debut']:%d/%m/%Y} au {r['fin']:%d/%m/%Y}", n)]
    if r["annuel_note"]:
        corps.append(Paragraph("Les indicateurs marqués (a) sont calculés sur l'année civile de la période : ils ne sont pas disponibles par mois, trimestre ou semestre.", pt))
    if r["projet"]:
        s = r["projet"]["synthese"]
        corps += [Paragraph(f"Fiche : {r['projet']['type']}", h2), tableau([["Rubrique", "Montant"], ["Recette prévue (TTC)", _fmt(float(s["prevu"]), "FCFA")], ["Facturé", _fmt(float(s["facture"]), "FCFA")],
                                                                             ["Encaissé", _fmt(float(s["encaisse"]), "FCFA")], ["Reste à recouvrer", _fmt(float(s["reste"]), "FCFA")],
                                                                             ["Produits HT", _fmt(float(s["produits_ht"]), "FCFA")], ["Coûts directs", _fmt(float(s["couts"]), "FCFA")],
                                                                             ["Marge", _fmt(float(s["marge"]), "FCFA")]], [9 * cm, 8 * cm]),
                  Paragraph(f"Documents rattachés dans la GED : {r['projet']['documents']}", n)]
    for cat, lib in kpis.CATEGORIES:
        lignes = [i for i in r["indicateurs"] if i["categorie"] == cat]
        if not lignes:
            continue
        corps.append(Paragraph(lib, h2))
        corps.append(tableau([["Indicateur", "Valeur"]] + [[P(i["libelle"] + (" (a)" if i["annuel"] and r["annuel_note"] else "")), P(_fmt(i["valeur"], i["unite"]))] for i in lignes], [11.5 * cm, 5.6 * cm]))
    if r["objectifs"]:
        corps.append(Paragraph("Objectifs annuels : prévu / réalisé", h2))
        corps.append(tableau([["Indicateur", "Cible", "Attendu à ce jour", "Réalisé", "Situation"]] + [[P(o["libelle"]), P(_fmt(float(o["cible"]), o["unite"])), P(_fmt(float(o["attendu"]), o["unite"])),
                                                                                                         P(_fmt(float(o["realise"]) if o["realise"] is not None else None, o["unite"])), P(STATUTS[o["statut"]])] for o in r["objectifs"]],
                             [6.2 * cm, 2.6 * cm, 3 * cm, 2.6 * cm, 2.7 * cm]))
    if r["activites"]:
        corps.append(Paragraph(f"Activités de la période ({len(r['activites'])})", h2))
        corps.append(tableau([["Date", "Type", "Activité", "Statut"]] + [[P(f"{d:%d/%m/%Y}"), P(t), P(lib), P(st)] for t, lib, st, d in r["activites"][:60]], [2.2 * cm, 3.6 * cm, 8.4 * cm, 2.9 * cm]))
        if len(r["activites"]) > 60:
            corps.append(Paragraph(f"… et {len(r['activites']) - 60} autre(s) : voir l'export Excel.", pt))
    doc.build(corps)
    return buf.getvalue()


def xlsx(r):
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill

    wb = Workbook()
    ws = wb.active
    ws.title = "Synthèse"
    ent = PatternFill("solid", fgColor="1F3A5F")

    def entete(feuille, titres, largeurs):
        feuille.append(titres)
        for c in feuille[feuille.max_row]:
            c.font, c.fill = Font(bold=True, color="FFFFFF"), ent
        for i, l in enumerate(largeurs):
            feuille.column_dimensions[chr(65 + i)].width = l

    ws.append([r["titre"]])
    ws["A1"].font = Font(bold=True, size=14)
    ws.append([f"Portée : {r['portee_libelle']}"])
    ws.append([f"Période : du {r['debut']:%d/%m/%Y} au {r['fin']:%d/%m/%Y}"])
    if r["annuel_note"]:
        ws.append(["Indicateurs annuels (a) : calculés sur l'année civile de la période."])
    ws.append([])
    entete(ws, ["Catégorie", "Indicateur", "Valeur", "Unité", "Annuel"], [34, 58, 16, 10, 9])
    for i in r["indicateurs"]:
        ws.append([i["categorie_libelle"], i["libelle"], i["valeur"], i["unite"], "oui" if i["annuel"] else ""])
    if r["projet"]:
        s = r["projet"]["synthese"]
        ws.append([])
        ws.append([f"Fiche : {r['projet']['type']} · {r['projet']['libelle']}"])
        for k, lib in (("prevu", "Recette prévue (TTC)"), ("facture", "Facturé"), ("encaisse", "Encaissé"), ("reste", "Reste à recouvrer"), ("produits_ht", "Produits HT"), ("couts", "Coûts directs"), ("marge", "Marge")):
            ws.append([lib, "", float(s[k]), "FCFA"])
    if r["objectifs"]:
        wo = wb.create_sheet("Objectifs")
        entete(wo, ["Indicateur", "Cible", "Attendu à ce jour", "Réalisé", "Atteinte (%)", "Situation"], [58, 14, 18, 14, 14, 18])
        for o in r["objectifs"]:
            wo.append([o["libelle"], float(o["cible"]), float(o["attendu"]), float(o["realise"]) if o["realise"] is not None else None, o["taux_atteinte"], STATUTS[o["statut"]]])
    if r["activites"]:
        wa = wb.create_sheet("Activités")
        entete(wa, ["Date", "Type", "Activité", "Statut"], [12, 30, 70, 22])
        for t, lib, st, d in r["activites"]:
            wa.append([d, t, lib, st])
            wa.cell(row=wa.max_row, column=1).number_format = "DD/MM/YYYY"
    for feuille in wb:
        for ligne in feuille.iter_rows():
            for c in ligne:
                c.alignment = Alignment(vertical="top", wrap_text=True)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def archiver(user, r):
    """Dépose le rapport (PDF) dans la GED, dans « Pilotage › Rapports d'activité » : même document mis à jour (versions) si le rapport est régénéré."""
    from django.core.files.base import ContentFile

    d = dfir_ged.deposer(ContentFile(pdf(r), name=f"{r['periodicite']}-{r['debut']:%Y-%m}-{r['portee']}.pdf"), titre=f"{r['titre']} ({r['portee_libelle']})",
                         chemin_categorie=["Pilotage", "Rapports d'activité"], code_dossier=None, dossier=None, auteur=user, confidentialite="interne",
                         commentaire=f"Rapport généré le {timezone.localdate():%d/%m/%Y}")
    return d
