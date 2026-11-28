"""Synchronisation du référentiel Tiers avec les anciennes tables (conservées)."""
from django.contrib.auth.models import User

from comptabilite_ecritures.models import CompteComptable
from comptabilite_fournisseurs.models import FournisseurComptable
from daaf_achats.models import Fournisseur

from .models import Tiers


def _compte(numero):
    return CompteComptable.objects.filter(numero=numero).first()


def synchroniser_tiers():
    """Crée ou met à jour un Tiers pour chaque ancien fournisseur et chaque
    client du labo. Idempotent ; ne supprime jamais rien. Un fournisseur présent
    dans les deux anciennes tables (même raison sociale) donne un seul Tiers."""
    bilan = {"crees": 0, "mis_a_jour": 0}
    c401, c411 = _compte("401"), _compte("411")

    for f in FournisseurComptable.objects.all():
        t = Tiers.objects.filter(source_fournisseur_compta=f).first() or Tiers.objects.filter(
            raison_sociale__iexact=f.raison_sociale, source_fournisseur_compta__isnull=True
        ).first()
        defaults = dict(raison_sociale=f.raison_sociale, rccm=f.rccm, adresse=f.adresse, telephone=f.telephone, email=f.email,
                        rib=f.rib, contact_nom=f.contact_nom, actif=f.actif, type_tiers="FOURNISSEUR", compte_collectif=c401)
        if t:
            for k, v in defaults.items():
                if k == "type_tiers":
                    continue  # on ne change jamais le type d'un tiers existant
                if k == "actif" or v not in ("", None):
                    setattr(t, k, v)
            t.source_fournisseur_compta = f
            t.save()
            bilan["mis_a_jour"] += 1
        else:
            Tiers.objects.create(source_fournisseur_compta=f, **defaults)
            bilan["crees"] += 1

    for f in Fournisseur.objects.all():
        t = Tiers.objects.filter(source_fournisseur_achat=f).first() or Tiers.objects.filter(
            raison_sociale__iexact=f.nom, source_fournisseur_achat__isnull=True
        ).first()
        if t:
            t.source_fournisseur_achat = f
            if not t.contact_nom and f.contact:
                t.contact_nom = f.contact
            t.save()
            bilan["mis_a_jour"] += 1
        else:
            Tiers.objects.create(source_fournisseur_achat=f, raison_sociale=f.nom, contact_nom=f.contact, actif=f.actif,
                                 type_tiers="FOURNISSEUR", compte_collectif=c401)
            bilan["crees"] += 1

    # Clients du laboratoire (comptes dont le profil labo a le rôle CLIENT)
    try:
        from clients.models import ClientProfile

        for cp in ClientProfile.objects.filter(role="CLIENT").select_related("user"):
            u = cp.user
            nom = getattr(cp, "raison_sociale", "") or u.get_full_name() or u.username
            t = Tiers.objects.filter(source_client_user=u).first()
            if t:
                t.raison_sociale = nom or t.raison_sociale
                t.email = u.email or t.email
                t.save()
                bilan["mis_a_jour"] += 1
            else:
                Tiers.objects.create(source_client_user=u, raison_sociale=nom, email=u.email, type_tiers="CLIENT", compte_collectif=c411)
                bilan["crees"] += 1
    except Exception:  # pragma: no cover - module labo absent
        pass
    return bilan
