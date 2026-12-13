"""Dossier client : ouverture automatique et index des documents du client, regroupés par affaire (demande de devis)."""
from datetime import date, datetime, time

from django.utils import timezone

from clients.permissions_catalog import user_has_permission

from .models import DossierClient

TYPES = {
    "DEMANDE_DEVIS": "Demande de devis", "DEVIS": "Devis", "BON_COMMANDE": "Bon de commande", "FACTURE": "Facture", "FET": "Fiche d'exécution des travaux",
    "PIECE_RECEPTION": "Photo / pièce de réception", "REGISTRE": "Entrée au registre du laboratoire", "TRAITEMENT": "Fiche de traitement des calculs",
    "PAILLASSE": "Fiche de paillasse scannée", "RAPPORT": "Rapport d'essai", "COMPLEMENT": "Demande de complément à la réception",
}


def ouvrir(client, fet=None):
    """Dossier du client (créé à la première fiche d'exécution des travaux)."""
    d = DossierClient.objects.filter(client=client).first()
    if d:
        return d
    profil = getattr(client, "client_profile", None)
    code = getattr(profil, "code_client", "") or f"C{client.pk:05d}"
    return DossierClient.objects.create(numero=f"DOS-{code}", client=client, fet_origine=fet)


def rattraper():
    """Clients qui ont déjà des fiches d'exécution : ouvre leur dossier."""
    from qualite.models import FicheExecutionTravaux

    for f in FicheExecutionTravaux.objects.filter(demande__client__dossier_labo__isnull=True).select_related("demande__client__client_profile").order_by("id")[:300]:
        ouvrir(f.demande.client, f)


def _dt(v):
    if v is None:
        return None
    if isinstance(v, datetime):
        return v
    if isinstance(v, date):
        return timezone.make_aware(datetime.combine(v, time(12, 0)))
    return None


def _nom_client(c):
    profil = getattr(c, "client_profile", None)
    return getattr(profil, "raison_sociale", "") or c.get_full_name() or c.username


def documents(dossier, user):
    """Tous les documents du client, du plus récent au plus ancien."""
    from facturation.models import BonCommande, Facture, Proforma
    from labo_circuit.models import DemandeComplement, EntreeRegistre
    from labo_fiches.models import FicheTraitement, PieceTraitement
    from labo_reception.models import PieceEchantillon
    from qualite.models import FicheExecutionTravaux, RapportEssaiLabo

    c = dossier.client
    # factures et montants : facturation, réception et secrétariat (droit d'éditer et d'envoyer les documents au client), pas le personnel technique
    finances = user_has_permission(user, "facturation.view") or user_has_permission(user, "rapports.editer")
    out = []

    def doc(type_, id_, reference, titre, quand, affaire, statut="", service=None, echantillon=None, telechargement=None, extra=None):
        out.append({"type": type_, "type_libelle": TYPES[type_], "id": id_, "reference": reference or "", "titre": titre, "date": _dt(quand), "affaire": affaire or "",
                    "service": service or "", "statut": statut or "", "echantillon": echantillon or "", "telechargement": telechargement, **(extra or {})})

    for dv in c.demandes_devis.all():
        doc("DEMANDE_DEVIS", dv.pk, dv.numero, f"{dv.type_analyse}{' - ' + dv.objet if dv.objet else ''}", dv.created_at, dv.numero, dv.get_statut_display())
    for p in Proforma.objects.filter(client=c).select_related("demande_devis"):
        doc("DEVIS", p.pk, p.numero, f"Devis {p.numero} - {p.montant_ttc} {p.devise} TTC" if finances else f"Devis {p.numero}", p.date_emission,
            p.demande_devis.numero if p.demande_devis_id else "", p.get_statut_display(), telechargement={"kind": "devis", "id": p.pk, "nom": p.numero})
    for b in BonCommande.objects.filter(client=c).select_related("proforma__demande_devis"):
        doc("BON_COMMANDE", b.pk, b.numero, f"Bon de commande {b.numero}", b.date_emission, b.proforma.demande_devis.numero if b.proforma.demande_devis_id else "",
            b.get_statut_display(), telechargement={"kind": "bon_commande", "id": b.pk, "nom": b.numero})
    if finances:
        for f in Facture.objects.filter(client=c).select_related("proforma__demande_devis"):
            aff = f.proforma.demande_devis.numero if f.proforma_id and f.proforma.demande_devis_id else ""
            doc("FACTURE", f.pk, f.numero, f"Facture {f.numero} - {f.montant_ttc} {f.devise} TTC", f.date_emission, aff, f.get_statut_display(),
                telechargement={"kind": "facture", "id": f.pk, "nom": f.numero})
    fets = FicheExecutionTravaux.objects.filter(demande__client=c).select_related("demande__demande_devis").prefetch_related("suivis_labo__laboratoire", "echantillons")
    for f in fets:
        aff = f.demande.demande_devis.numero if f.demande.demande_devis_id else f.demande.numero
        doc("FET", f.pk, f.numero, f"FET {f.numero} - {', '.join(e.code_echantillon for e in f.echantillons.all())}", f.created_at, aff, f.get_statut_display(),
            ", ".join(s.laboratoire.nom for s in f.suivis_labo.all()), telechargement={"kind": "fet", "id": f.pk, "nom": f.numero})
    for p in PieceEchantillon.objects.filter(echantillon__demande__client=c).select_related("echantillon__demande__demande_devis"):
        e = p.echantillon
        doc("PIECE_RECEPTION", p.pk, p.nom_original, f"{p.get_type_piece_display()} - {p.legende or p.nom_original}", p.created_at,
            e.demande.demande_devis.numero if e.demande.demande_devis_id else "", "", echantillon=e.code_echantillon,
            telechargement={"kind": "piece_reception", "id": p.pk, "echantillon": e.pk, "nom": p.nom_original})
    for r in EntreeRegistre.objects.filter(fiche__demande__client=c).select_related("service", "fiche__demande__demande_devis", "suivi__validation"):
        v = getattr(r.suivi, "validation", None)
        doc("REGISTRE", r.pk, r.numero, f"Registre {r.numero} - FET {r.fiche.numero}", r.date_entree,
            r.fiche.demande.demande_devis.numero if r.fiche.demande.demande_devis_id else "", v.get_statut_display() if v else "", r.service.nom,
            ", ".join(x["code"] for x in r.echantillons))
    for t in FicheTraitement.objects.filter(echantillon__demande__client=c).select_related("echantillon__demande__demande_devis", "service").prefetch_related("fiches__version__gabarit"):
        e = t.echantillon
        aff = e.demande.demande_devis.numero if e.demande.demande_devis_id else ""
        params = ", ".join(f.version.gabarit.titre for f in t.fiches.all() if f.statut != "ANNULEE")
        doc("TRAITEMENT", t.pk, t.numero, f"Fiche de traitement {t.numero}{' - ' + params if params else ''}", t.created_at, aff, t.get_statut_display(),
            t.service.nom if t.service_id else "", e.code_echantillon, telechargement={"kind": "traitement", "id": t.pk, "nom": t.numero})
    for p in PieceTraitement.objects.filter(traitement__echantillon__demande__client=c).select_related("traitement__echantillon__demande__demande_devis", "traitement__service"):
        t, e = p.traitement, p.traitement.echantillon
        doc("PAILLASSE" if p.type_piece == "PAILLASSE" else "PIECE_RECEPTION", p.pk, p.nom_original, f"{p.get_type_piece_display()} - {t.numero}", p.created_at,
            e.demande.demande_devis.numero if e.demande.demande_devis_id else "", "", t.service.nom if t.service_id else "", e.code_echantillon,
            telechargement={"kind": "piece_traitement", "id": p.pk, "traitement": t.pk, "nom": p.nom_original})
    for r in RapportEssaiLabo.objects.filter(fiche__demande__client=c).select_related("laboratoire", "fiche__demande__demande_devis").prefetch_related("envois", "fiche__echantillons"):
        envois = ", ".join(sorted({x.get_canal_display() for x in r.envois.all() if x.succes}))
        doc("RAPPORT", r.pk, r.reference or "Non numéroté", f"Rapport d'essai {r.reference or '(page de garde à éditer)'}", r.date_edition or r.created_at,
            r.fiche.demande.demande_devis.numero if r.fiche.demande.demande_devis_id else "", r.get_statut_display() + (f" - envoyé ({envois})" if envois else ""),
            r.laboratoire.nom, ", ".join(e.code_echantillon for e in r.fiche.echantillons.all()), telechargement={"kind": "rapport", "id": r.pk, "nom": r.reference or str(r.pk)})
    for d in DemandeComplement.objects.filter(fiche__demande__client=c).select_related("fiche__demande__demande_devis", "service", "echantillon"):
        doc("COMPLEMENT", d.pk, d.numero, f"{d.get_type_demande_display()} - {d.objet}", d.created_at,
            d.fiche.demande.demande_devis.numero if d.fiche.demande.demande_devis_id else "", d.get_statut_display(), d.service.nom if d.service_id else "",
            d.echantillon.code_echantillon if d.echantillon_id else "")
    out.sort(key=lambda x: x["date"] or _dt(date.min.replace(year=2000)), reverse=True)
    return out


def filtrer(docs, p):
    """Filtres de l'écran : type, affaire, service, période, texte libre (référence, titre, échantillon)."""
    if p.get("type"):
        types = set(p["type"].split(","))
        docs = [d for d in docs if d["type"] in types]
    if p.get("affaire"):
        docs = [d for d in docs if d["affaire"] == p["affaire"]]
    if p.get("service"):
        docs = [d for d in docs if p["service"].lower() in d["service"].lower()]
    if p.get("du"):
        du = date.fromisoformat(p["du"])
        docs = [d for d in docs if d["date"] and timezone.localtime(d["date"]).date() >= du]
    if p.get("au"):
        au = date.fromisoformat(p["au"])
        docs = [d for d in docs if d["date"] and timezone.localtime(d["date"]).date() <= au]
    if p.get("q"):
        q = p["q"].lower()
        docs = [d for d in docs if q in f"{d['reference']} {d['titre']} {d['echantillon']} {d['affaire']}".lower()]
    return docs


def resume(dossier, docs=None):
    from facturation.models import DemandeAnalyse

    c = dossier.client
    profil = getattr(c, "client_profile", None)
    demandes = DemandeAnalyse.objects.filter(client=c)
    return {"id": dossier.pk, "numero": dossier.numero, "client": _nom_client(c), "client_id": c.pk, "code_client": getattr(profil, "code_client", "") or "",
            "email": c.email, "telephone": getattr(profil, "telephone", "") or "", "adresse": getattr(profil, "adresse", "") or "",
            "nb_affaires": c.demandes_devis.count(), "nb_demandes": demandes.count(), "en_cours": demandes.exclude(statut="RESULTATS_ENVOYES").count(),
            "nb_documents": len(docs) if docs is not None else None, "derniere_activite": docs[0]["date"] if docs else dossier.updated_at,
            "created_at": dossier.created_at, "notes": dossier.notes}
