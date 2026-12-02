"""Exports Excel des états de stock."""
import io
from datetime import date

from django.http import HttpResponse


def _classeur(titre, sous_titre, colonnes, rows, totaux=()):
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
        ws.append([float(r[k]) if hasattr(r.get(k), "quantize") else r.get(k) for _, k in colonnes])
    if rows and totaux:
        ws.append([("Total" if i == 0 else (f"=SUM({chr(65 + i)}5:{chr(65 + i)}{4 + len(rows)})" if k in totaux else "")) for i, (_, k) in enumerate(colonnes)])
        for cell in ws[ws.max_row]:
            cell.font = Font(bold=True)
    for i, (_, k) in enumerate(colonnes):
        ws.column_dimensions[chr(65 + i)].width = 42 if k in ("designation", "article", "direction") else 18
    ws.freeze_panes = "A5"
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def stock_xlsx(rows, au):
    cols = [("Référence", "reference"), ("Désignation", "designation"), ("Catégorie", "categorie"), ("Unité", "unite"), ("Quantité", "quantite"), ("Coût moyen", "cout_moyen"), ("Valeur", "valeur")]
    return _classeur("État de stock valorisé", f"Situation au {(au or date.today()):%d/%m/%Y}", cols, rows, ("valeur",))


def consommations_xlsx(d):
    cols = [("Service", "direction"), ("Article", "article"), ("Unité", "unite"), ("Quantité", "quantite"), ("Valeur", "valeur")]
    return _classeur("Consommations par service", f"Du {d['debut']:%d/%m/%Y} au {d['fin']:%d/%m/%Y}", cols, d["detail"], ("valeur",))


def reponse_xlsx(contenu, nom):
    r = HttpResponse(contenu, content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    r["Content-Disposition"] = f'attachment; filename="{nom}"'
    return r
