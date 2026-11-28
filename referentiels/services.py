"""Services partagés des référentiels (exercices, paramètres)."""
from rest_framework.exceptions import ValidationError

from .models import ExerciceBudgetaire, Parametre


def get_parametre(cle, defaut=None):
    p = Parametre.objects.filter(cle=cle).first()
    if p is None:
        return defaut
    v = p.valeur_typee()
    return defaut if v is None else v


def exercice_pour_date(d):
    return ExerciceBudgetaire.objects.filter(date_debut__lte=d, date_fin__gte=d).first()


def verifier_exercice_ouvert(d):
    """Refuse l'écriture si la date tombe dans un exercice non ouvert.
    Si aucun exercice ne couvre la date, l'écriture n'est refusée que si le
    paramètre `exercice_obligatoire` est vrai (désactivé par défaut pour ne
    pas bloquer l'existant avant la mise en place des exercices)."""
    if d is None:
        return
    ex = exercice_pour_date(d)
    if ex is None:
        if get_parametre("exercice_obligatoire", False):
            raise ValidationError({"detail": f"Aucun exercice budgétaire ne couvre la date {d}."})
        return
    if not ex.ouvert_aux_ecritures:
        raise ValidationError(
            {"detail": f"L'exercice {ex.code} est {ex.get_statut_display().lower()} : aucune écriture n'est possible."}
        )
