"""Lot 5 DFIR - Innovation et transfert de compétences : boîte à idées (grille d'évaluation, décision par le circuit DFIR_IDEE),
projets d'innovation (équipe du Lot 3, étapes, budget lu dans l'analytique DAAF), prototypes versionnés et testés,
méthodes et procédés versionnés et validés, actions de transfert (acquis et application), mesure de l'impact.
Les indicateurs historiques (prototype réalisé, méthode développée, mise en œuvre) sont alimentés automatiquement."""
from decimal import Decimal

from django.db import transaction
from django.db.models import Avg, Max
from django.utils import timezone
from rest_framework.exceptions import ValidationError

from .models import (ActionTransfert, BeneficiaireTransfert, EvaluationIdee, IdeeInnovation, MethodeProcede, ProjetInnovation, Prototype)

OBJ_IDEE = "dfir_innovation.IdeeInnovation"


def _numero(prefixe, modele, champ="numero"):
    base = f"{prefixe}-{timezone.localdate().year}-"
    n = modele.objects.filter(**{f"{champ}__startswith": base}).count() + 1
    while modele.objects.filter(**{champ: f"{base}{n:04d}"}).exists():
        n += 1
    return f"{base}{n:04d}"


def membre_de(user, p):
    f = getattr(user, "formateur_dfir", None)
    return bool(f and (p.responsable_id == f.pk or p.equipe.filter(intervenant=f).exclude(statut="ANNULEE").exists()))


# ---------------------------------------------------------------- Boîte à idées
@transaction.atomic
def deposer_idee(data, user, request=None):
    """Toute idée déposée part en évaluation (circuit DFIR_IDEE : évaluation par le chef de service Recherche et Innovation)."""
    from workflow import engine
    from workflow.models import CircuitValidation

    if not getattr(user, "profile", None):
        raise ValidationError({"detail": "La boîte à idées est réservée aux agents du LANEMA."})
    idee = IdeeInnovation.objects.create(**data, auteur=user, numero=_numero("IDEE", IdeeInnovation))
    c = CircuitValidation.objects.filter(code="DFIR_IDEE").first()
    if c is None:
        raise ValidationError({"detail": "Circuit DFIR_IDEE absent : lancer setup_dfir_lot1."})
    try:
        inst = engine.demarrer(c, objet_type=OBJ_IDEE, objet_id=idee.pk, objet_ref=idee.numero, libelle=f"Idée d'innovation : {idee.titre}", demandeur=user, request=request)
    except engine.ValidationError as e:
        raise ValidationError({"detail": str(e)})
    idee.instance_validation = inst
    idee.save(update_fields=["instance_validation"])
    if inst.statut != "EN_COURS":
        appliquer_decision(inst)
    return idee


def evaluer_idee(idee, user, data):
    if idee.statut != "EN_EVALUATION":
        raise ValidationError({"detail": "Idée déjà décidée."})
    if idee.auteur_id == user.pk:
        raise ValidationError({"detail": "On n'évalue pas sa propre idée."})
    notes = {}
    for k, _ in EvaluationIdee.CRITERES:
        try:
            v = int(data.get(k))
        except (TypeError, ValueError):
            raise ValidationError({k: "Note de 1 à 5 requise."})
        if not 1 <= v <= 5:
            raise ValidationError({k: "Note de 1 à 5."})
        notes[k] = v
    ev, _ = EvaluationIdee.objects.update_or_create(idee=idee, evaluateur=user, defaults={**notes, "avis": data.get("avis") or "RETENIR",
                                                                                         "commentaire": (data.get("commentaire") or "")[:3000]})
    return ev


def score(idee):
    evs = list(idee.evaluations.all())
    return round(sum(e.score for e in evs) / len(evs), 2) if evs else None


def appliquer_decision(instance):
    if instance.objet_type != OBJ_IDEE:
        return
    idee = IdeeInnovation.objects.filter(pk=instance.objet_id, statut="EN_EVALUATION").first()
    if idee is None:
        return
    if instance.statut == "APPROUVEE":
        idee.statut, idee.motif = "RETENUE", ""
    else:
        a = instance.actions.filter(decision="REJETE").order_by("-created_at").first()
        idee.statut, idee.motif = "REJETEE", a.commentaire if a else ""
    idee.save(update_fields=["statut", "motif"])
    from workflow.engine import notifier

    notifier(idee.auteur, "Votre idée d'innovation", f"« {idee.titre} » : {'retenue' if idee.statut == 'RETENUE' else 'non retenue'}"
             + (f" ({idee.motif})" if idee.motif else ""), lien="/dfir/innovation")


@transaction.atomic
def lancer_projet(idee, data, user):
    if idee.statut != "RETENUE":
        raise ValidationError({"detail": "Seule une idée retenue devient un projet."})
    p = ProjetInnovation.objects.create(reference=_numero("PI", ProjetInnovation, "reference"), idee=idee, titre=data.get("titre") or idee.titre,
                                        description=idee.description, objectifs=data.get("objectifs") or idee.benefices, responsable=data.get("responsable"),
                                        date_fin_prevue=data.get("date_fin_prevue"), budget_previsionnel=data.get("budget_previsionnel") or 0, cree_par=user)
    idee.statut = "PROJET"
    idee.save(update_fields=["statut"])
    return p


@transaction.atomic
def ajouter_membre(p, intervenant, role, heures, user):
    from dfir_formateurs.models import AffectationIntervenant

    if p.statut != "EN_COURS":
        raise ValidationError({"detail": "Projet clos."})
    if p.equipe.filter(intervenant=intervenant).exclude(statut="ANNULEE").exists():
        raise ValidationError({"detail": f"{intervenant.nom_complet} fait déjà partie de l'équipe."})
    debut = timezone.localtime(p.date_lancement).date()
    return AffectationIntervenant.objects.create(intervenant=intervenant, projet_innovation=p, type_activite="AUTRE", libelle=f"Innovation : {p.titre}"[:255],
                                                 reference=p.reference, role=role or "MEMBRE", date_debut=debut, date_fin=p.date_fin_prevue or debut, bloquant=False,
                                                 heures_prevues=Decimal(str(heures or 0)), cree_par=user)


def mettre_en_oeuvre(p, description, jour=None):
    if not (description or "").strip():
        raise ValidationError({"mise_en_oeuvre": "Décrire où et comment l'innovation est mise en œuvre."})
    p.mis_en_oeuvre, p.mise_en_oeuvre, p.date_mise_en_oeuvre = True, description, jour or timezone.localdate()
    p.save(update_fields=["mis_en_oeuvre", "mise_en_oeuvre", "date_mise_en_oeuvre"])
    return p


def cloturer(p, statut, motif=""):
    if p.statut != "EN_COURS":
        raise ValidationError({"detail": "Projet déjà clos."})
    if statut == "ABANDONNE" and not motif.strip():
        raise ValidationError({"motif": "Motif obligatoire."})
    p.statut, p.date_fin_reelle, p.motif = statut, timezone.localdate(), motif
    p.save(update_fields=["statut", "date_fin_reelle", "motif"])
    p.equipe.filter(statut="PREVUE").update(statut="ANNULEE" if statut == "ABANDONNE" else "REALISEE")
    return p


# ---------------------------------------------------------------- Prototypes
def nouvelle_version_prototype(p, nom, data):
    v = (Prototype.objects.filter(projet=p, nom=nom).aggregate(m=Max("version"))["m"] or 0) + 1
    return Prototype.objects.create(projet=p, nom=nom, version=v, **data)


def valider_prototype(proto, user):
    if proto.statut not in ("EN_CONCEPTION", "EN_TEST"):
        raise ValidationError({"detail": "Prototype déjà validé ou abandonné."})
    if not proto.tests.filter(conforme=True).exists():
        raise ValidationError({"detail": "Au moins un test conforme est requis pour valider le prototype."})
    if proto.tests.order_by("-date_test", "-created_at").first().conforme is False:
        raise ValidationError({"detail": "Le dernier test n'est pas conforme."})
    proto.statut, proto.valide_par, proto.valide_le = "VALIDE", user, timezone.now()
    proto.save(update_fields=["statut", "valide_par", "valide_le"])
    ProjetInnovation.objects.filter(pk=proto.projet_id).update(prototype_realise=True)
    return proto


# ---------------------------------------------------------------- Méthodes et procédés
def nouvelle_version_methode(m, user):
    if m.statut != "VALIDEE":
        raise ValidationError({"detail": "Seule la version en vigueur peut être révisée."})
    if MethodeProcede.objects.filter(code=m.code, statut__in=("BROUILLON", "A_VALIDER")).exists():
        raise ValidationError({"detail": "Une révision est déjà en cours pour cette méthode."})
    v = (MethodeProcede.objects.filter(code=m.code).aggregate(m=Max("version"))["m"] or 0) + 1
    return MethodeProcede.objects.create(projet=m.projet, type_methode=m.type_methode, code=m.code, titre=m.titre, version=v, domaine_application=m.domaine_application,
                                         contenu=m.contenu, redige_par=user)


def soumettre_methode(m):
    if m.statut not in ("BROUILLON", "REJETEE"):
        raise ValidationError({"detail": "Méthode déjà soumise ou validée."})
    if len(m.contenu.strip()) < 20:
        raise ValidationError({"contenu": "Décrire la méthode (principe, mode opératoire, critères)."})
    m.statut, m.motif = "A_VALIDER", ""
    m.save(update_fields=["statut", "motif"])
    return m


@transaction.atomic
def decider_methode(m, user, valider, motif=""):
    if m.statut != "A_VALIDER":
        raise ValidationError({"detail": "Méthode non soumise."})
    if m.redige_par_id == user.pk:
        raise ValidationError({"detail": "La méthode est validée par une autre personne que son rédacteur."})
    if not valider:
        if not motif.strip():
            raise ValidationError({"motif": "Motif obligatoire."})
        m.statut, m.motif = "REJETEE", motif
        m.save(update_fields=["statut", "motif"])
        return m
    MethodeProcede.objects.filter(code=m.code, statut="VALIDEE").exclude(pk=m.pk).update(statut="REMPLACEE")
    m.statut, m.valide_par, m.valide_le = "VALIDEE", user, timezone.now()
    m.save(update_fields=["statut", "valide_par", "valide_le"])
    if m.projet_id:
        ProjetInnovation.objects.filter(pk=m.projet_id).update(methode_developpee=True)
    return m


# ---------------------------------------------------------------- Transfert de compétences
def creer_action(data, user):
    return ActionTransfert.objects.create(**data, numero=_numero("TC", ActionTransfert), cree_par=user)


def bilan_action(a):
    b = list(a.beneficiaires.all())
    evalues = [x for x in b if x.niveau_avant and x.niveau_apres]
    progres = [x for x in evalues if x.niveau_apres > x.niveau_avant]
    app = [x for x in b if x.application != "NON_EVALUEE"]
    return {"beneficiaires": len(b), "evalues": len(evalues), "progression": len(progres),
            "taux_acquisition": round(len(progres) / len(evalues) * 100, 1) if evalues else None,
            "application_evaluee": len(app), "appliquee": sum(1 for x in app if x.application == "APPLIQUEE"),
            "taux_application": round(sum(1 for x in app if x.application in ("APPLIQUEE", "PARTIELLE")) / len(app) * 100, 1) if app else None}


def terminer_action(a, bilan=""):
    if a.statut not in ("PLANIFIEE", "EN_COURS"):
        raise ValidationError({"detail": "Action déjà close."})
    if not a.beneficiaires.exists():
        raise ValidationError({"detail": "Aucun bénéficiaire enregistré."})
    if a.beneficiaires.filter(niveau_apres__isnull=True).exists():
        raise ValidationError({"detail": "Évaluer les acquis (niveau après) de chaque bénéficiaire avant de terminer."})
    a.statut, a.bilan = "TERMINEE", bilan or a.bilan
    a.save(update_fields=["statut", "bilan"])
    return a


# ---------------------------------------------------------------- Impact
def _moyenne(valeurs):
    return round(sum(valeurs) / len(valeurs), 2) if valeurs else None


def impact(annee=None):
    annee = annee or timezone.localdate().year
    idees = IdeeInnovation.objects.filter(created_at__year=annee)
    projets = ProjetInnovation.objects.all()
    benef = BeneficiaireTransfert.objects.filter(action__date_debut__year=annee, action__statut__in=("EN_COURS", "TERMINEE"))
    evalues = benef.filter(niveau_avant__isnull=False, niveau_apres__isnull=False)
    progres = sum(1 for b in evalues if b.niveau_apres > b.niveau_avant)
    app = benef.exclude(application="NON_EVALUEE")
    return {
        "annee": annee,
        "idees": {s: idees.filter(statut=s).count() for s, _ in IdeeInnovation.STATUTS},
        "idees_total": idees.count(),
        "score_moyen_retenues": _moyenne([e.score for e in EvaluationIdee.objects.filter(idee__in=idees.filter(statut__in=("RETENUE", "PROJET")))]),
        "projets": {s: projets.filter(statut=s).count() for s, _ in ProjetInnovation.STATUT_CHOICES},
        "innovations_developpees": projets.filter(statut="ACHEVE").count(),
        "innovations_mises_en_oeuvre": projets.filter(mis_en_oeuvre=True).count(),
        "prototypes_valides": Prototype.objects.filter(statut="VALIDE").count(),
        "prototypes_en_test": Prototype.objects.filter(statut="EN_TEST").count(),
        "methodes_en_vigueur": MethodeProcede.objects.filter(statut="VALIDEE").count(),
        "methodes_a_valider": MethodeProcede.objects.filter(statut="A_VALIDER").count(),
        "transferts": ActionTransfert.objects.filter(date_debut__year=annee).exclude(statut="ANNULEE").count(),
        "beneficiaires": benef.count(),
        "taux_acquisition": round(progres / evalues.count() * 100, 1) if evalues.exists() else None,
        "taux_application": round(app.filter(application__in=("APPLIQUEE", "PARTIELLE")).count() / app.count() * 100, 1) if app.exists() else None,
        "idees_en_attente": IdeeInnovation.objects.filter(statut="EN_EVALUATION").count(),
        "idees_retenues_sans_projet": IdeeInnovation.objects.filter(statut="RETENUE").count(),
    }
