"""PDF du Lot 2 DFIR : convocations, feuilles d'émargement, attestations et certificats avec QR code de vérification."""
import io

from django.conf import settings
from django.utils import timezone

ORANGE = (1, 0.51, 0)
ENTETE = "LANEMA - Direction de la Formation, de l'Innovation et de la Recherche"


def _canvas(paysage=False):
    from reportlab.lib.pagesizes import A4, landscape
    from reportlab.pdfgen import canvas

    buf = io.BytesIO()
    taille = landscape(A4) if paysage else A4
    return buf, canvas.Canvas(buf, pagesize=taille), taille


def _bandeau(c, larg, haut, titre_droite=""):
    from reportlab.lib.units import cm

    c.setFillColorRGB(*ORANGE)
    c.rect(0, haut - 1.6 * cm, larg, 1.6 * cm, fill=1, stroke=0)
    c.setFillColorRGB(1, 1, 1)
    c.setFont("Helvetica-Bold", 9 if titre_droite else 11)
    c.drawString(1.5 * cm, haut - 1.0 * cm, ENTETE)
    c.setFont("Helvetica-Bold", 11)
    if titre_droite:
        c.drawRightString(larg - 1.5 * cm, haut - 1.0 * cm, titre_droite)
    c.setFillColorRGB(0.12, 0.12, 0.12)


def _lignes(c, x, y, texte, police="Helvetica", taille=10, largeur=90, interligne=0.5):
    from reportlab.lib.units import cm

    c.setFont(police, taille)
    for para in (texte or "").splitlines() or [""]:
        mots, cur = para.split(), ""
        for m in mots:
            if len(cur) + len(m) + 1 > largeur and cur:
                c.drawString(x, y, cur)
                y -= interligne * cm
                cur = m
            else:
                cur = f"{cur} {m}".strip()
        c.drawString(x, y, cur)
        y -= interligne * cm
    return y


def _salle(nom):
    return nom if nom.lower().startswith("salle") else f"salle {nom}"


def _dates_session(s):
    seances = list(s.seances.select_related("salle"))
    if seances:
        return [f"{x.date:%d/%m/%Y} de {x.heure_debut:%H:%M} à {x.heure_fin:%H:%M}" + (f" - {_salle(x.salle.nom)}" if x.salle else "") for x in seances]
    d = timezone.localtime(s.date_debut)
    fin = timezone.localtime(s.date_fin_prevue) if s.date_fin_prevue else None
    return [f"Du {d:%d/%m/%Y %H:%M}" + (f" au {fin:%d/%m/%Y %H:%M}" if fin else "")]


def convocations_pdf(session, inscriptions):
    from reportlab.lib.units import cm

    buf, c, (larg, haut) = _canvas()
    f = session.formation
    lieu = session.lieu or (f"LANEMA - {_salle(session.salle.nom)}" if session.salle else "LANEMA")
    for ins in inscriptions:
        _bandeau(c, larg, haut, "CONVOCATION")
        p = ins.participant
        y = haut - 3.2 * cm
        c.setFont("Helvetica", 10)
        c.drawRightString(larg - 1.5 * cm, y, f"Abidjan, le {timezone.localdate():%d/%m/%Y}")
        y -= 1.2 * cm
        c.setFont("Helvetica-Bold", 11)
        c.drawString(1.5 * cm, y, str(p))
        if p.entreprise:
            y -= 0.5 * cm
            c.setFont("Helvetica", 10)
            c.drawString(1.5 * cm, y, p.entreprise.nom)
        y -= 1.4 * cm
        c.setFont("Helvetica-Bold", 16)
        c.drawString(1.5 * cm, y, "Convocation à une session de formation")
        y -= 1.0 * cm
        y = _lignes(c, 1.5 * cm, y, f"Madame, Monsieur, vous êtes convoqué(e) à la formation « {f.titre} » (session {session.code or session.pk}), "
                                     f"organisée par la DFIR du LANEMA, aux dates suivantes :", largeur=95)
        y -= 0.2 * cm
        for ligne in _dates_session(session):
            c.setFont("Helvetica-Bold", 10)
            c.drawString(2.0 * cm, y, f"- {ligne}")
            y -= 0.55 * cm
        y -= 0.3 * cm
        c.setFont("Helvetica", 10)
        c.drawString(1.5 * cm, y, f"Lieu : {lieu}")
        y -= 0.55 * cm
        if f.duree_heures:
            c.drawString(1.5 * cm, y, f"Durée : {f.duree_heures} heures")
            y -= 0.55 * cm
        if f.prerequis:
            y -= 0.3 * cm
            c.setFont("Helvetica-Bold", 10)
            c.drawString(1.5 * cm, y, "Prérequis")
            y = _lignes(c, 1.5 * cm, y - 0.5 * cm, f.prerequis, largeur=100)
        if f.objectifs:
            y -= 0.3 * cm
            c.setFont("Helvetica-Bold", 10)
            c.drawString(1.5 * cm, y, "Objectifs")
            y = _lignes(c, 1.5 * cm, y - 0.5 * cm, f.objectifs[:900], largeur=100)
        y -= 0.6 * cm
        y = _lignes(c, 1.5 * cm, y, "Merci de vous présenter 15 minutes avant le début de la première séance, muni(e) de cette convocation. "
                                     "La présence est constatée par émargement à chaque séance.", largeur=100)
        c.setFont("Helvetica-Bold", 10)
        c.drawString(larg - 8 * cm, 4.5 * cm, "Le Directeur de la DFIR")
        c.setFont("Helvetica", 7.5)
        c.drawString(1.5 * cm, 1.2 * cm, f"Inscription n° {ins.pk} - document généré le {timezone.localtime():%d/%m/%Y %H:%M}")
        c.showPage()
    c.save()
    return buf.getvalue()


def feuille_emargement_pdf(seance):
    from reportlab.lib.units import cm

    buf, c, (larg, haut) = _canvas()
    s = seance.session
    _bandeau(c, larg, haut, "FEUILLE D'ÉMARGEMENT")
    y = haut - 2.6 * cm
    c.setFont("Helvetica-Bold", 13)
    c.drawString(1.5 * cm, y, s.formation.titre[:80])
    y -= 0.6 * cm
    c.setFont("Helvetica", 10)
    c.drawString(1.5 * cm, y, f"Session {s.code or s.pk} - séance du {seance.date:%d/%m/%Y} de {seance.heure_debut:%H:%M} à {seance.heure_fin:%H:%M}"
                 + (f" - {_salle(seance.salle.nom)}" if seance.salle else ""))
    y -= 0.5 * cm
    if seance.formateur:
        c.drawString(1.5 * cm, y, f"Formateur : {seance.formateur.nom_complet}")
        y -= 0.5 * cm
    y -= 0.4 * cm
    cols = [1.5 * cm, 2.5 * cm, 9.0 * cm, 14.5 * cm, larg - 1.5 * cm]
    entetes = ["N°", "Participant", "Entreprise", "Signature"]

    def entete(y):
        c.setFillColorRGB(0.95, 0.95, 0.95)
        c.rect(cols[0], y - 0.25 * cm, cols[-1] - cols[0], 0.75 * cm, fill=1, stroke=0)
        c.setFillColorRGB(0.12, 0.12, 0.12)
        c.setFont("Helvetica-Bold", 9)
        for i, t in enumerate(entetes):
            c.drawString(cols[i] + 0.15 * cm, y, t)
        return y - 0.75 * cm

    y = entete(y)
    c.setFont("Helvetica", 9)
    for n, ins in enumerate(s.inscriptions.filter(statut="INSCRIT").select_related("participant__entreprise").order_by("participant__nom"), 1):
        if y < 2.5 * cm:
            c.showPage()
            y = entete(haut - 2 * cm)
            c.setFont("Helvetica", 9)
        h = 1.0 * cm
        c.setStrokeColorRGB(0.75, 0.75, 0.75)
        c.rect(cols[0], y - h + 0.5 * cm, cols[-1] - cols[0], h, fill=0, stroke=1)
        for xx in cols[1:-1]:
            c.line(xx, y - h + 0.5 * cm, xx, y + 0.5 * cm)
        c.drawString(cols[0] + 0.15 * cm, y, str(n))
        c.drawString(cols[1] + 0.15 * cm, y, str(ins.participant)[:38])
        c.drawString(cols[2] + 0.15 * cm, y, (ins.participant.entreprise.nom if ins.participant.entreprise else "")[:30])
        y -= h
    c.setFont("Helvetica", 9)
    c.drawString(1.5 * cm, 1.8 * cm, "Signature du formateur :")
    c.setFont("Helvetica", 7.5)
    c.drawString(1.5 * cm, 1.0 * cm, f"Généré le {timezone.localtime():%d/%m/%Y %H:%M} - la saisie de référence est l'émargement enregistré dans e-services.")
    c.save()
    return buf.getvalue()


def lien_verification(cert):
    return f"{getattr(settings, 'FRONTEND_BASE_URL', '')}/dfir/verifier-certificat/{cert.code_verification}"


def attestation_pdf(cert):
    """Certificat de réussite ou attestation de participation, avec QR code renvoyant à la page publique de vérification."""
    from reportlab.graphics import renderPDF
    from reportlab.graphics.barcode import qr
    from reportlab.graphics.shapes import Drawing
    from reportlab.lib.units import cm

    buf, c, (larg, haut) = _canvas(paysage=True)
    ins = cert.inscription
    s, f = ins.session, ins.session.formation
    certificat = getattr(cert, "type_document", "CERTIFICAT") == "CERTIFICAT"
    c.setStrokeColorRGB(*ORANGE)
    c.setLineWidth(3)
    c.rect(0.8 * cm, 0.8 * cm, larg - 1.6 * cm, haut - 1.6 * cm)
    c.setFillColorRGB(*ORANGE)
    c.rect(0.8 * cm, haut - 2.6 * cm, larg - 1.6 * cm, 1.8 * cm, fill=1, stroke=0)
    c.setFillColorRGB(1, 1, 1)
    c.setFont("Helvetica-Bold", 14)
    c.drawCentredString(larg / 2, haut - 1.9 * cm, ENTETE)
    c.setFillColorRGB(0.12, 0.12, 0.12)
    c.setFont("Helvetica-Bold", 30)
    c.drawCentredString(larg / 2, haut - 4.6 * cm, "Certificat de formation" if certificat else "Attestation de participation")
    c.setFont("Helvetica", 14)
    c.drawCentredString(larg / 2, haut - 6.3 * cm, "Le LANEMA certifie que" if certificat else "Le LANEMA atteste que")
    c.setFont("Helvetica-Bold", 24)
    c.drawCentredString(larg / 2, haut - 7.7 * cm, str(ins.participant))
    if ins.participant.entreprise:
        c.setFont("Helvetica", 12)
        c.drawCentredString(larg / 2, haut - 8.5 * cm, ins.participant.entreprise.nom)
    c.setFont("Helvetica", 14)
    c.drawCentredString(larg / 2, haut - 9.7 * cm, "a suivi avec succès la formation" if certificat else "a participé à la formation")
    c.setFont("Helvetica-Bold", 19)
    c.drawCentredString(larg / 2, haut - 10.9 * cm, f.titre[:70])
    debut = timezone.localtime(s.date_debut)
    # dates de déroulement (séances), pas la date administrative de clôture
    fin = timezone.localtime(s.date_fin_prevue or s.date_fin_reelle or s.date_debut)
    c.setFont("Helvetica", 12)
    periode = f"du {debut:%d/%m/%Y} au {fin:%d/%m/%Y}" if debut.date() != fin.date() else f"le {debut:%d/%m/%Y}"
    c.drawCentredString(larg / 2, haut - 11.9 * cm, periode + (f" - durée : {f.duree_heures} heures" if f.duree_heures else ""))
    if cert.annule:
        c.setFillColorRGB(0.8, 0.1, 0.1)
        c.setFont("Helvetica-Bold", 40)
        c.drawCentredString(larg / 2, haut / 2, "ANNULÉ")
        c.setFillColorRGB(0.12, 0.12, 0.12)
    w = qr.QrCodeWidget(lien_verification(cert))
    x0, y0, x1, y1 = w.getBounds()
    t = 3.2 * cm
    d = Drawing(t, t, transform=[t / (x1 - x0), 0, 0, t / (y1 - y0), 0, 0])
    d.add(w)
    renderPDF.draw(d, c, 1.6 * cm, 1.4 * cm)
    c.setFont("Helvetica", 8.5)
    c.drawString(5.0 * cm, 3.6 * cm, f"N° {cert.numero}")
    c.drawString(5.0 * cm, 3.1 * cm, f"Délivré le {timezone.localtime(cert.date_delivrance):%d/%m/%Y}")
    c.drawString(5.0 * cm, 2.6 * cm, "Authenticité vérifiable en scannant le QR code ou sur :")
    c.setFont("Helvetica", 7.5)
    c.drawString(5.0 * cm, 2.15 * cm, lien_verification(cert))
    c.setFont("Helvetica-Bold", 11)
    c.drawCentredString(larg - 6.5 * cm, 3.6 * cm, "Le Directeur de la DFIR")
    c.showPage()
    c.save()
    return buf.getvalue()
