"""Lot 4 DFIR - Recherche scientifique et études techniques : projets et études (circuit de validation), équipe (affectations
du Lot 3), planning par étapes et jalons validés, retards, rapports versionnés avec validation scientifique, publications,
valorisation. Le budget réel est celui du projet financé de l'analytique DAAF (aucun suivi financier parallèle)."""
from datetime import timedelta
from decimal import Decimal

from django.db import transaction
from django.utils import timezone
from rest_framework.exceptions import ValidationError

from .models import EtapeProjet, ProjetRecherche, PublicationScientifique, RapportRecherche, VersionRapport

OBJ_PROJET, OBJ_RAPPORT = "dfir_recherche.ProjetRecherche", "dfir_recherche.RapportRecherche"


def _numero(prefixe, modele, champ="reference"):
    base = f"{prefixe}-{timezone.localdate().year}-"
    n = modele.objects.filter(**{f"{champ}__startswith": base}).count() + 1
    while modele.objects.filter(**{champ: f"{base}{n:04d}"}).exists():
        n += 1
    return f"{base}{n:04d}"


def _demarrer(code, objet_type, obj, ref, libelle, user, request):
    from workflow import engine
    from workflow.models import CircuitValidation

    c = CircuitValidation.objects.filter(code=code).first()
    if c is None:
        raise ValidationError({"detail": f"Circuit {code} absent : lancer setup_dfir_lot1."})
    try:
        return engine.demarrer(c, objet_type=objet_type, objet_id=obj.pk, objet_ref=ref, libelle=libelle, demandeur=user, request=request)
    except engine.ValidationError as e:
        raise ValidationError({"detail": str(e)})


def _motif(instance):
    a = instance.actions.filter(decision="REJETE").order_by("-created_at").first()
    return a.commentaire if a else ""


def membre_de(user, p):
    f = getattr(user, "formateur_dfir", None)
    return bool(f and (p.responsable_id == f.pk or p.equipe.filter(intervenant=f).exclude(statut="ANNULEE").exists()))


# ---------------------------------------------------------------- Projets et études
def creer_projet(data, user):
    prefixe = "PR" if data.get("type_projet", "RECHERCHE") == "RECHERCHE" else "ET"
    return ProjetRecherche.objects.create(**data, reference=_numero(prefixe, ProjetRecherche), statut="PROPOSE", cree_par=user)


@transaction.atomic
def soumettre_projet(p, user, request=None):
    if p.statut not in ("PROPOSE", "REJETE"):
        raise ValidationError({"detail": "Projet déjà soumis ou en cours."})
    manquants = [l for l, ok in (("objectifs", p.objectifs.strip()), ("responsable", p.responsable_id),
                                 ("problématique" if not p.est_etude else "besoin", (p.besoin if p.est_etude else p.problematique).strip())) if not ok]
    if manquants:
        raise ValidationError({"detail": "Dossier incomplet : " + ", ".join(manquants) + "."})
    code = "DFIR_ETUDE" if p.est_etude else "DFIR_PROJET_RECHERCHE"
    inst = _demarrer(code, OBJ_PROJET, p, p.reference, f"{'Étude' if p.est_etude else 'Projet de recherche'} : {p.titre}", user, request)
    p.instance_validation, p.statut, p.motif = inst, "EN_VALIDATION", ""
    p.save(update_fields=["instance_validation", "statut", "motif"])
    if inst.statut != "EN_COURS":
        appliquer_decision(inst)
    return p


@transaction.atomic
def ajouter_membre(p, intervenant, role, heures, user, debut=None, fin=None):
    from dfir_formateurs.models import AffectationIntervenant

    if p.statut in ("ACHEVE", "ABANDONNE"):
        raise ValidationError({"detail": "Projet clos."})
    if p.equipe.filter(intervenant=intervenant).exclude(statut="ANNULEE").exists():
        raise ValidationError({"detail": f"{intervenant.nom_complet} fait déjà partie de l'équipe."})
    debut = debut or p.date_debut_prevue or timezone.localdate()
    fin = fin or p.date_fin_prevue or debut
    if fin < debut:
        raise ValidationError({"detail": "Période invalide."})
    # Un projet ne bloque pas l'agenda (temps partiel) : pas de contrôle de conflit, contrairement aux missions.
    return AffectationIntervenant.objects.create(intervenant=intervenant, projet=p, type_activite="ETUDE" if p.est_etude else "RECHERCHE", libelle=p.titre,
                                                 reference=p.reference, role=role or "MEMBRE", date_debut=debut, date_fin=fin, bloquant=False,
                                                 heures_prevues=Decimal(str(heures or 0)), cree_par=user)


def cloturer_projet(p):
    if p.statut != "EN_COURS":
        raise ValidationError({"detail": "Seul un projet en cours peut être achevé."})
    if not p.rapports.filter(type_rapport="FINAL", statut="VALIDE").exists():
        raise ValidationError({"detail": "Un rapport final validé est requis pour achever le projet."})
    if p.etapes.exclude(statut="VALIDEE").exists():
        raise ValidationError({"detail": "Toutes les étapes doivent être validées."})
    p.statut, p.date_fin_reelle = "ACHEVE", timezone.localdate()
    p.save(update_fields=["statut", "date_fin_reelle"])
    for a in p.equipe.filter(statut="PREVUE"):
        a.statut, a.heures_realisees = "REALISEE", a.heures_realisees or a.heures_prevues
        a.save(update_fields=["statut", "heures_realisees"])
    return p


def abandonner(p, motif):
    if p.statut in ("ACHEVE", "ABANDONNE"):
        raise ValidationError({"detail": "Projet déjà clos."})
    if not (motif or "").strip():
        raise ValidationError({"motif": "Motif obligatoire."})
    p.statut, p.motif, p.date_fin_reelle = "ABANDONNE", motif, timezone.localdate()
    p.save(update_fields=["statut", "motif", "date_fin_reelle"])
    p.equipe.filter(statut="PREVUE").update(statut="ANNULEE")
    return p


# ---------------------------------------------------------------- Étapes et jalons
def soumettre_etape(e, user):
    if e.projet.statut != "EN_COURS":
        raise ValidationError({"detail": "Le projet n'est pas en cours."})
    if e.statut not in ("A_FAIRE", "EN_COURS", "A_REPRENDRE"):
        raise ValidationError({"detail": "Étape déjà soumise ou validée."})
    e.statut, e.avancement, e.soumise_par, e.date_fin_reelle = "SOUMISE", 100, user, timezone.localdate()
    e.save(update_fields=["statut", "avancement", "soumise_par", "date_fin_reelle"])
    return e


def decider_etape(e, user, valider, commentaire=""):
    if e.statut != "SOUMISE":
        raise ValidationError({"detail": "Étape non soumise."})
    if e.soumise_par_id == user.pk:
        raise ValidationError({"detail": "L'étape est validée par une autre personne que celle qui l'a soumise."})
    if not valider and not (commentaire or "").strip():
        raise ValidationError({"commentaire": "Préciser ce qui est à reprendre."})
    e.statut = "VALIDEE" if valider else "A_REPRENDRE"
    e.validee_par, e.validee_le, e.commentaire = (user, timezone.now(), commentaire) if valider else (None, None, commentaire)
    if not valider:
        e.avancement = min(e.avancement, 90)
    e.save(update_fields=["statut", "validee_par", "validee_le", "commentaire", "avancement"])
    return e


def retards(qs=None):
    jour = timezone.localdate()
    qs = qs if qs is not None else EtapeProjet.objects.all()
    return qs.filter(projet__statut="EN_COURS", date_fin_prevue__lt=jour).exclude(statut__in=("VALIDEE", "SOUMISE")).select_related("projet__responsable__user")


def avancement(p):
    etapes = list(p.etapes.all())
    if not etapes:
        return None
    return round(sum(100 if e.statut == "VALIDEE" else e.avancement for e in etapes) / len(etapes), 1)


# ---------------------------------------------------------------- Rapports versionnés
@transaction.atomic
def deposer_version(r, fichier, user, commentaire=""):
    if r.statut in ("EN_VALIDATION", "VALIDE"):
        raise ValidationError({"detail": "Rapport en validation ou validé : plus de nouvelle version."})
    n = (r.versions.order_by("-numero").values_list("numero", flat=True).first() or 0) + 1
    return VersionRapport.objects.create(rapport=r, numero=n, fichier=fichier, commentaire=commentaire[:255], depose_par=user)


@transaction.atomic
def soumettre_rapport(r, user, request=None):
    if r.statut not in ("BROUILLON", "A_REPRENDRE"):
        raise ValidationError({"detail": "Rapport déjà soumis ou validé."})
    if not r.versions.exists():
        raise ValidationError({"detail": "Déposer au moins une version du rapport."})
    if r.projet.statut != "EN_COURS":
        raise ValidationError({"detail": "Le projet n'est pas en cours."})
    inst = _demarrer("DFIR_RAPPORT_RECHERCHE", OBJ_RAPPORT, r, r.projet.reference, f"{r.get_type_rapport_display()} : {r.titre}", user, request)
    r.instance_validation, r.statut, r.motif = inst, "EN_VALIDATION", ""
    r.save(update_fields=["instance_validation", "statut", "motif"])
    if inst.statut != "EN_COURS":
        appliquer_decision(inst)
    return r


def appliquer_decision(instance):
    if instance.objet_type == OBJ_PROJET:
        p = ProjetRecherche.objects.filter(pk=instance.objet_id, statut="EN_VALIDATION").first()
        if p:
            ok = instance.statut == "APPROUVEE"
            p.statut, p.motif = ("EN_COURS", "") if ok else ("REJETE", _motif(instance))
            p.save(update_fields=["statut", "motif"])
    elif instance.objet_type == OBJ_RAPPORT:
        r = RapportRecherche.objects.filter(pk=instance.objet_id, statut="EN_VALIDATION").first()
        if r:
            ok = instance.statut == "APPROUVEE"
            r.statut, r.motif = ("VALIDE", "") if ok else ("A_REPRENDRE", _motif(instance))
            r.valide, r.date_validation = ok, timezone.localdate() if ok else None
            r.save(update_fields=["statut", "motif", "valide", "date_validation"])


# ---------------------------------------------------------------- Publications
def changer_statut_publication(pub, statut, jour=None):
    ordre = ["EN_REDACTION", "SOUMISE", "ACCEPTEE", "PUBLIEE"]
    if statut not in dict(PublicationScientifique.STATUTS):
        raise ValidationError({"statut": "Statut inconnu."})
    if pub.statut == "PUBLIEE":
        raise ValidationError({"detail": "Publication déjà publiée."})
    if statut in ordre and pub.statut in ordre and ordre.index(statut) < ordre.index(pub.statut):
        raise ValidationError({"detail": "Retour en arrière impossible."})
    jour = jour or timezone.localdate()
    pub.statut = statut
    if statut == "SOUMISE" and not pub.date_soumission:
        pub.date_soumission = jour
    if statut == "PUBLIEE":
        if not (pub.support and pub.auteurs):
            raise ValidationError({"detail": "Auteurs et support (revue, conférence) requis pour une publication publiée."})
        pub.date_publication = pub.date_publication or jour
    pub.save()
    return pub


# ---------------------------------------------------------------- Suivi financier (analytique DAAF)
def finances(p):
    if not p.projet_finance_id:
        return {"budget_previsionnel": p.budget_previsionnel, "projet_finance": None}
    from analytique.services import rapport_projet

    r = rapport_projet(p.projet_finance)
    return {"budget_previsionnel": p.budget_previsionnel, "projet_finance": {"id": p.projet_finance_id, "code": p.projet_finance.code, "intitule": p.projet_finance.intitule},
            **{k: r[k] for k in ("financement", "recu", "budget", "engage", "liquide", "paye", "taux_execution")}, "alertes": r["alertes"][:5]}


# ---------------------------------------------------------------- Tableau de bord
def tableau_de_bord(annee=None):
    annee = annee or timezone.localdate().year
    jour = timezone.localdate()
    projets = ProjetRecherche.objects.all()
    en_cours = projets.filter(statut="EN_COURS")
    pubs = PublicationScientifique.objects.all()
    return {
        "annee": annee,
        "projets": {s: projets.filter(statut=s, type_projet="RECHERCHE").count() for s, _ in ProjetRecherche.STATUT_CHOICES},
        "etudes": {s: projets.filter(statut=s).exclude(type_projet="RECHERCHE").count() for s, _ in ProjetRecherche.STATUT_CHOICES},
        "publications": {s: pubs.filter(statut=s).count() for s, _ in PublicationScientifique.STATUTS},
        "publiees_annee": pubs.filter(statut="PUBLIEE", date_publication__year=annee).count(),
        "rapports_valides_annee": RapportRecherche.objects.filter(valide=True, date_validation__year=annee).count(),
        "a_traiter": {
            "etapes_a_valider": EtapeProjet.objects.filter(statut="SOUMISE").count(),
            "etapes_en_retard": retards().count(),
            "rapports_en_validation": RapportRecherche.objects.filter(statut="EN_VALIDATION").count(),
            "projets_en_validation": projets.filter(statut="EN_VALIDATION").count(),
            "jalons_30_jours": EtapeProjet.objects.filter(jalon=True, projet__statut="EN_COURS", date_fin_prevue__range=(jour, jour + timedelta(days=30))).exclude(statut="VALIDEE").count(),
        },
        "en_retard": [{"projet": e.projet_id, "reference": e.projet.reference, "titre": e.projet.titre, "etape": e.intitule, "jalon": e.jalon, "echeance": e.date_fin_prevue,
                       "retard_jours": (jour - e.date_fin_prevue).days, "responsable": e.projet.responsable.nom_complet if e.projet.responsable_id else None}
                      for e in retards()[:10]],
        "projets_en_cours": [{"id": p.pk, "reference": p.reference, "titre": p.titre, "type": p.get_type_projet_display(), "avancement": avancement(p), "fin": p.date_fin_prevue}
                             for p in en_cours.prefetch_related("etapes")[:10]],
    }
