"""Étiquettes d'échantillons imprimables (PDF A4, planche de 12 étiquettes), avec QR code renvoyant à la fiche de l'échantillon."""
import io

from django.conf import settings


def lien_fiche(e):
    return f"{getattr(settings, 'FRONTEND_BASE_URL', '')}/app/echantillons/registre?code={e.code_echantillon}"


def _coupe(texte, n):
    texte = " ".join((texte or "").split())
    return texte if len(texte) <= n else texte[: n - 1] + "…"


def etiquettes_pdf(echantillons):
    from reportlab.graphics import renderPDF
    from reportlab.graphics.barcode import qr
    from reportlab.graphics.shapes import Drawing
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.units import cm
    from reportlab.pdfgen import canvas

    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A4)
    c.setTitle("Étiquettes d'échantillons")
    colonnes, lignes = 2, 6
    larg, haut = 9.5 * cm, 4.4 * cm
    marge_x, marge_y = (A4[0] - colonnes * larg) / 2, (A4[1] - lignes * haut) / 2
    for i, e in enumerate(echantillons):
        pos = i % (colonnes * lignes)
        if i and pos == 0:
            c.showPage()
        x = marge_x + (pos % colonnes) * larg
        y = A4[1] - marge_y - (pos // colonnes + 1) * haut
        c.setStrokeColorRGB(0.75, 0.8, 0.85)
        c.setDash(2, 2)
        c.rect(x, y, larg, haut)
        c.setDash()
        # QR code
        taille = 3.0 * cm
        w = qr.QrCodeWidget(lien_fiche(e))
        b = w.getBounds()
        d = Drawing(taille, taille, transform=[taille / (b[2] - b[0]), 0, 0, taille / (b[3] - b[1]), 0, 0])
        d.add(w)
        renderPDF.draw(d, c, x + larg - taille - 0.35 * cm, y + haut - taille - 0.5 * cm)
        c.setFillColorRGB(0.35, 0.4, 0.45)
        c.setFont("Helvetica", 6.5)
        c.drawString(x + 0.4 * cm, y + haut - 0.5 * cm, "LANEMA · LABORATOIRE D'ANALYSE")
        c.setFillColorRGB(0.06, 0.09, 0.16)
        c.setFont("Helvetica-Bold", 15)
        c.drawString(x + 0.4 * cm, y + haut - 1.3 * cm, e.code_echantillon)
        c.setFont("Helvetica-Bold", 8.5)
        c.drawString(x + 0.4 * cm, y + haut - 1.85 * cm, _coupe(e.designation, 42))
        c.setFont("Helvetica", 7.5)
        lignes_txt = []
        r = getattr(e, "reception", None)
        if r is not None and r.matrice_id:
            lignes_txt.append(f"Matrice : {_coupe(r.matrice.libelle, 38)}")
        if e.demande_id:
            lignes_txt.append(f"Demande : {_coupe(str(e.demande), 40)}")
        lignes_txt.append(f"Reçu le {e.date_reception:%d/%m/%Y}" + (f" · {_coupe(e.quantite, 18)}" if e.quantite else ""))
        analyses = ", ".join(a.libelle.split(" · ")[0] for a in e.analyses.exclude(statut="ANNULEE")[:6])
        if analyses:
            lignes_txt.append(f"Analyses : {_coupe(analyses, 44)}")
        if e.emplacement_stockage:
            lignes_txt.append(f"Stockage : {_coupe(e.emplacement_stockage, 40)}")
        for k, t in enumerate(lignes_txt[:5]):
            c.drawString(x + 0.4 * cm, y + haut - 2.4 * cm - k * 0.4 * cm, t)
        c.setFont("Helvetica", 5.5)
        c.setFillColorRGB(0.5, 0.55, 0.6)
        c.drawRightString(x + larg - 0.35 * cm, y + 0.25 * cm, "Scanner pour ouvrir la fiche")
    c.save()
    return buf.getvalue()
