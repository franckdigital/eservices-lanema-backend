"""Exports Excel des états patrimoniaux."""
import io
from datetime import date

from django.http import HttpResponse

REGISTRE = [("N° d'inventaire", "numero"), ("Désignation", "designation"), ("Catégorie", "categorie"), ("Statut", "statut_libelle"), ("Acquisition", "date_acquisition"),
            ("Valeur d'acquisition", "valeur_acquisition"), ("Amortissements", "amortissements"), ("Dépréciations", "depreciations"), ("VNC", "vnc"), ("Direction", "direction"),
            ("Localisation", "localisation"), ("Responsable", "responsable"), ("Fournisseur", "fournisseur"), ("N° de série", "numero_serie")]
MONTANTS = {"valeur_acquisition", "amortissements", "depreciations", "vnc", "ouverture", "acquisitions", "sorties", "brut", "dotation"}


def _classeur(titre, sous_titre, colonnes, rows, total_cols=()):
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill

    wb = Workbook()
    ws = wb.active
    ws.title = titre[:31]
    ws["A1"] = titre
    ws["A1"].font = Font(bold=True, size=14)
    ws["A2"] = f"{sous_titre} - édité le {date.today():%d/%m/%Y} - montants en FCFA"
    ws.append([])
    ws.append([c[0] for c in colonnes])
    for cell in ws[4]:
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="1F3A5F")
        cell.alignment = Alignment(wrap_text=True, vertical="center")
    for r in rows:
        ws.append([float(r[k]) if k in MONTANTS and r.get(k) is not None else (str(r[k]) if hasattr(r.get(k), "isoformat") else r.get(k)) for _, k in colonnes])
    if rows and total_cols:
        ws.append([("Total" if i == 0 else (f"=SUM({chr(65 + i)}5:{chr(65 + i)}{4 + len(rows)})" if k in total_cols else "")) for i, (_, k) in enumerate(colonnes)])
        for cell in ws[ws.max_row]:
            cell.font = Font(bold=True)
    for i, (_, k) in enumerate(colonnes):
        ws.column_dimensions[chr(65 + i)].width = 40 if k in ("designation", "categorie", "localisation") else 18
        if k in MONTANTS:
            for row in ws.iter_rows(min_row=5, min_col=i + 1, max_col=i + 1):
                row[0].number_format = "# ##0"
    ws.freeze_panes = "A5"
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def registre_xlsx(rows, au):
    return _classeur("Registre des immobilisations", f"Situation au {au:%d/%m/%Y}", REGISTRE, rows, ("valeur_acquisition", "amortissements", "depreciations", "vnc"))


def categories_xlsx(rows, exercice):
    cols = [("Catégorie", "categorie"), ("Ouverture", "ouverture"), ("Acquisitions", "acquisitions"), ("Sorties", "sorties"), ("Valeur brute", "brut"), ("Amortissements cumulés", "amortissements"),
            ("Dotation de l'exercice", "dotation"), ("Dépréciations", "depreciations"), ("VNC", "vnc")]
    return _classeur("État patrimonial par catégorie", f"Exercice {exercice.code}", cols, rows, ("ouverture", "acquisitions", "sorties", "brut", "amortissements", "dotation", "depreciations", "vnc"))


def reponse_xlsx(contenu, nom):
    r = HttpResponse(contenu, content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    r["Content-Disposition"] = f'attachment; filename="{nom}"'
    return r
