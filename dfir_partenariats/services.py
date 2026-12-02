"""Lot 7 DFIR - Partenariats : conventions (circuit DFIR_CONVENTION : directeur DFIR puis Directeur général), signature,
échéances et préavis, renouvellement, résiliation ; engagements ; collaborations ; évaluation et impact des partenariats."""
from datetime import timedelta

from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from rest_framework.exceptions import ValidationError

from .models import Collaboration, ConventionPartenariat, EngagementConvention, EvaluationPartenariat, Partenaire

OBJ_CONVENTION = "dfir_partenariats.ConventionPartenariat"
ALERTE_JOURS = 90  # fenêtre d'alerte d'échéance (hypothèse à valider avec la DFIR)


def _numero(prefixe, modele, champ="numero"):
    base = f"{prefixe}-{timezone.localdate().year}-"
    n = modele.objects.filter(**{f"{champ}__startswith": base}).count() + 1
    while modele.objects.filter(**{champ: f"{base}{n:04d}"}).exists():
        n += 1
    return f"{base}{n:04d}"


# ---------------------------------------------------------------- Conventions
def creer_convention(data, user):
    return ConventionPartenariat.objects.create(**data, numero=_numero("CONV-DFIR", ConventionPartenariat), cree_par=user)


@transaction.atomic
def soumettre(c, user, request=None):
    from workflow import engine
    from workflow.models import CircuitValidation

    if c.statut not in ("PROJET", "REJETEE"):
        raise ValidationError({"detail": "Convention déjà soumise ou signée."})
    manquants = [l for l, ok in (("objet", c.objet.strip()), ("date d'effet", c.date_effet), ("au moins un engagement", c.engagements.exists())) if not ok]
    if manquants:
        raise ValidationError({"detail": "Convention incomplète : " + ", ".join(manquants) + "."})
    if c.date_echeance and c.date_effet and c.date_echeance <= c.date_effet:
        raise ValidationError({"date_echeance": "L'échéance doit suivre la date d'effet."})
    circuit = CircuitValidation.objects.filter(code="DFIR_CONVENTION").first()
    if circuit is None:
        raise ValidationError({"detail": "Circuit DFIR_CONVENTION absent : lancer setup_dfir_lot1."})
    try:
        inst = engine.demarrer(circuit, objet_type=OBJ_CONVENTION, objet_id=c.pk, objet_ref=c.numero, libelle=f"Convention avec {c.partenaire} : {c.objet}",
                               montant=c.montant or 0, demandeur=user, request=request)
    except engine.ValidationError as e:
        raise ValidationError({"detail": str(e)})
    c.instance_validation, c.statut, c.motif = inst, "EN_VALIDATION", ""
    c.save(update_fields=["instance_validation", "statut", "motif"])
    if inst.statut != "EN_COURS":
        appliquer_decision(inst)
    return c


def appliquer_decision(instance):
    if instance.objet_type != OBJ_CONVENTION:
        return
    c = ConventionPartenariat.objects.filter(pk=instance.objet_id, statut="EN_VALIDATION").first()
    if c is None:
        return
    if instance.statut == "APPROUVEE":
        c.statut, c.motif = "A_SIGNER", ""
    else:
        a = instance.actions.filter(decision="REJETE").order_by("-created_at").first()
        c.statut, c.motif = "REJETEE", a.commentaire if a else ""
    c.save(update_fields=["statut", "motif"])


@transaction.atomic
def enregistrer_signature(c, date_signature, document=None, signataires=None):
    if c.statut != "A_SIGNER":
        raise ValidationError({"detail": "La convention doit être validée (directeur DFIR et Directeur général) avant signature."})
    if date_signature > timezone.localdate():
        raise ValidationError({"date_signature": "Date de signature future."})
    if document is None and not c.document:
        raise ValidationError({"document": "Joindre la convention signée."})
    c.date_signature, c.statut = date_signature, "EN_VIGUEUR"
    if document is not None:
        c.document = document
    for k, v in (signataires or {}).items():
        if v:
            setattr(c, k, v)
    c.save()
    prec = c.convention_precedente
    if prec and prec.statut in ("EN_VIGUEUR", "EXPIREE"):
        prec.statut = "RENOUVELEE"
        prec.save(update_fields=["statut"])
    return c


@transaction.atomic
def renouveler(c, user):
    if c.statut not in ("EN_VIGUEUR", "EXPIREE"):
        raise ValidationError({"detail": "Seule une convention en vigueur ou expirée se renouvelle."})
    if c.renouvellements.exclude(statut__in=("REJETEE",)).exists():
        raise ValidationError({"detail": "Un renouvellement est déjà en cours."})
    duree = (c.date_echeance - c.date_effet) if (c.date_echeance and c.date_effet) else None
    effet = (c.date_echeance + timedelta(days=1)) if c.date_echeance else timezone.localdate()
    n = ConventionPartenariat.objects.create(numero=_numero("CONV-DFIR", ConventionPartenariat), partenaire=c.partenaire, type_convention=c.type_convention, objet=c.objet,
                                             description=c.description, signataire_lanema=c.signataire_lanema, signataire_partenaire=c.signataire_partenaire,
                                             date_effet=effet, date_echeance=effet + duree if duree else None, reconduction_tacite=c.reconduction_tacite,
                                             preavis_jours=c.preavis_jours, montant=c.montant, convention_precedente=c, cree_par=user)
    for e in c.engagements.all():
        EngagementConvention.objects.create(convention=n, partie=e.partie, description=e.description)
    return n


def resilier(c, motif):
    if c.statut != "EN_VIGUEUR":
        raise ValidationError({"detail": "Seule une convention en vigueur se résilie."})
    if not (motif or "").strip():
        raise ValidationError({"motif": "Motif obligatoire."})
    c.statut, c.motif = "RESILIEE", motif
    c.save(update_fields=["statut", "motif"])
    return c


def echeance_effective(c, jour=None):
    """Prochaine échéance (en tenant compte de la reconduction tacite annuelle à partir de l'échéance initiale)."""
    jour = jour or timezone.localdate()
    e = c.date_echeance
    if e and c.reconduction_tacite:
        while e < jour:
            e = e.replace(year=e.year + 1)
    return e


def situation(c, jour=None):
    jour = jour or timezone.localdate()
    e = echeance_effective(c, jour)
    if c.statut != "EN_VIGUEUR" or e is None:
        return {"echeance": e, "jours_restants": None, "niveau": None, "message": None}
    reste = (e - jour).days
    date_preavis = e - timedelta(days=c.preavis_jours)
    if reste < 0:
        return {"echeance": e, "jours_restants": reste, "niveau": "critique", "message": "Échéance dépassée : constater l'expiration ou renouveler."}
    if jour >= date_preavis:
        action = "dénoncer avant l'échéance pour ne pas la reconduire" if c.reconduction_tacite else "préparer le renouvellement"
        return {"echeance": e, "jours_restants": reste, "niveau": "critique" if reste <= 30 else "avertissement",
                "message": f"Préavis atteint ({c.preavis_jours} j) : {action}."}
    if reste <= ALERTE_JOURS:
        return {"echeance": e, "jours_restants": reste, "niveau": "info", "message": f"Échéance dans {reste} jours."}
    return {"echeance": e, "jours_restants": reste, "niveau": None, "message": None}


def constater_expirations(jour=None):
    """Conventions à durée déterminée, sans reconduction tacite, dont l'échéance est passée : EXPIREE."""
    jour = jour or timezone.localdate()
    qs = ConventionPartenariat.objects.filter(statut="EN_VIGUEUR", reconduction_tacite=False, date_echeance__lt=jour)
    return qs.update(statut="EXPIREE")


def alertes(jour=None):
    jour = jour or timezone.localdate()
    res = []
    for c in ConventionPartenariat.objects.filter(statut="EN_VIGUEUR").select_related("partenaire"):
        s = situation(c, jour)
        if s["niveau"]:
            res.append({"convention": c.pk, "numero": c.numero, "partenaire": str(c.partenaire), "objet": c.objet, **s})
    for e in EngagementConvention.objects.filter(statut="A_TENIR", echeance__lt=jour, convention__statut="EN_VIGUEUR").select_related("convention__partenaire"):
        res.append({"convention": e.convention_id, "numero": e.convention.numero, "partenaire": str(e.convention.partenaire), "objet": e.description,
                    "echeance": e.echeance, "jours_restants": (e.echeance - jour).days, "niveau": "avertissement",
                    "message": f"Engagement {'du LANEMA' if e.partie == 'LANEMA' else 'du partenaire'} non tenu à l'échéance."})
    return sorted(res, key=lambda a: ({"critique": 0, "avertissement": 1, "info": 2}[a["niveau"]], a["jours_restants"] or 0))


# ---------------------------------------------------------------- Évaluation et impact
def valider_notes(data):
    for k in ("respect_engagements", "qualite_collaboration", "apports", "visibilite"):
        try:
            v = int(data.get(k))
        except (TypeError, ValueError):
            raise ValidationError({k: "Note de 1 à 5 requise."})
        if not 1 <= v <= 5:
            raise ValidationError({k: "Note de 1 à 5."})


def impact_partenaire(p):
    collabs = p.collaborations.all()
    eng = EngagementConvention.objects.filter(convention__partenaire=p).exclude(statut="A_TENIR")
    tenus = eng.filter(statut__in=("TENU", "PARTIEL")).count()
    evals = list(p.evaluations.all())
    derniere = evals[0] if evals else None
    return {
        "conventions_en_vigueur": p.conventions.filter(statut="EN_VIGUEUR").count(),
        "collaborations": collabs.count(),
        "collaborations_realisees": collabs.filter(statut="REALISEE").count(),
        "par_type": {t: collabs.filter(type_collaboration=t).count() for t, _ in Collaboration.TYPES if collabs.filter(type_collaboration=t).exists()},
        "taux_engagements_tenus": round(tenus / eng.count() * 100, 1) if eng.exists() else None,
        "score_moyen": round(sum(e.score for e in evals) / len(evals), 2) if evals else None,
        "derniere_recommandation": derniere.get_recommandation_display() if derniere else None,
        "liens": {"projets_recherche": collabs.filter(projet_recherche__isnull=False).count(), "projets_innovation": collabs.filter(projet_innovation__isnull=False).count(),
                  "sessions": collabs.filter(session__isnull=False).count(), "missions": collabs.filter(mission__isnull=False).count(),
                  "publications": collabs.filter(publication__isnull=False).count()},
    }


def tableau_de_bord(annee=None):
    annee = annee or timezone.localdate().year
    conv = ConventionPartenariat.objects.all()
    collabs = Collaboration.objects.filter(Q(date_debut__year=annee) | Q(date_fin__year=annee)).exclude(statut="ANNULEE").distinct()
    evals = EvaluationPartenariat.objects.filter(annee=annee)
    return {
        "annee": annee,
        "partenaires_actifs": Partenaire.objects.filter(actif=True).count(),
        "par_categorie": [{"categorie": c or "Non classé", "nombre": Partenaire.objects.filter(actif=True, categorie__libelle=c).count() if c else Partenaire.objects.filter(actif=True, categorie__isnull=True).count()}
                          for c in sorted(set(Partenaire.objects.filter(actif=True).values_list("categorie__libelle", flat=True)), key=lambda x: x or "")],
        "conventions": {s: conv.filter(statut=s).count() for s, _ in ConventionPartenariat.STATUTS},
        "collaborations_annee": collabs.count(),
        "collaborations_par_type": {l: collabs.filter(type_collaboration=t).count() for t, l in Collaboration.TYPES},
        "score_moyen_annee": round(sum(e.score for e in evals) / evals.count(), 2) if evals.exists() else None,
        "alertes": alertes(),
    }
