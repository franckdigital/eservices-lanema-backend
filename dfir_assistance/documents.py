"""Ordre de mission PDF (Lot 6 DFIR)."""
from django.utils import timezone

from dfir_formations.documents import _bandeau, _canvas, _lignes


def ordre_mission_pdf(m):
    from reportlab.lib.units import cm

    buf, c, (larg, haut) = _canvas()
    _bandeau(c, larg, haut, "ORDRE DE MISSION")
    y = haut - 3.0 * cm
    c.setFont("Helvetica-Bold", 15)
    c.drawString(1.5 * cm, y, f"Ordre de mission n° {m.numero_om or '(non numéroté)'}")
    if m.statut in ("PREPARATION", "OM_VALIDATION"):
        c.setFillColorRGB(0.8, 0.1, 0.1)
        c.setFont("Helvetica-Bold", 10)
        c.drawRightString(larg - 1.5 * cm, y, "PROJET - NON VALIDÉ")
        c.setFillColorRGB(0.12, 0.12, 0.12)
    y -= 1.0 * cm

    def champ(lib, val, y):
        c.setFont("Helvetica-Bold", 10)
        c.drawString(1.5 * cm, y, lib)
        return _lignes(c, 5.5 * cm, y, val or "-", largeur=80)

    y = champ("Mission", f"{m.reference} - {m.objet}", y)
    y = champ("Entreprise", m.entreprise.nom + (f" ({m.contact.nom}, {m.contact.fonction})" if m.contact_id else ""), y)
    y = champ("Lieu", m.lieu, y)
    periode = f"Du {m.date_debut_prevue:%d/%m/%Y} au {m.date_fin_prevue:%d/%m/%Y}" if m.date_debut_prevue and m.date_fin_prevue else "-"
    y = champ("Période", periode, y)
    y = champ("Chef de mission", m.chef_mission.nom_complet if m.chef_mission_id else "-", y)
    y -= 0.3 * cm
    c.setFont("Helvetica-Bold", 10)
    c.drawString(1.5 * cm, y, "Intervenants")
    y -= 0.55 * cm
    c.setFont("Helvetica", 10)
    for a in m.experts.exclude(statut="ANNULEE").select_related("intervenant__user"):
        f = a.intervenant
        c.drawString(2.0 * cm, y, f"- {f.nom_complet} ({a.get_role_display().lower()}){' - ' + f.titre if f.titre else ''}"[:110])
        y -= 0.5 * cm
    y -= 0.3 * cm
    y = champ("Objectifs", m.objectifs, y)
    y = champ("Moyens", m.moyens, y)
    y -= 0.6 * cm
    y = _lignes(c, 1.5 * cm, y, "Les intervenants désignés sont autorisés à se rendre sur le lieu de la mission aux dates indiquées. Les frais de mission "
                                "sont pris en charge selon les règles en vigueur au LANEMA, sur demande de dépense validée.", largeur=100)
    if m.instance_om_id and m.statut not in ("PREPARATION", "OM_VALIDATION"):
        y -= 0.3 * cm
        c.setFont("Helvetica", 9)
        for a in m.instance_om.actions.select_related("etape", "acteur").order_by("created_at"):
            c.drawString(1.5 * cm, y, f"{a.etape.libelle if a.etape else ''} : {a.acteur.get_full_name() or a.acteur.username}, le {timezone.localtime(a.created_at):%d/%m/%Y}")
            y -= 0.45 * cm
    c.setFont("Helvetica-Bold", 10)
    c.drawString(larg - 8 * cm, 4.5 * cm, "Le Directeur de la DFIR")
    c.setFont("Helvetica", 7.5)
    c.drawString(1.5 * cm, 1.2 * cm, f"Document généré le {timezone.localtime():%d/%m/%Y %H:%M} - la validation de référence est enregistrée dans e-services.")
    c.save()
    return buf.getvalue()
