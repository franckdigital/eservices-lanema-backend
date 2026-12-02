"""Lot 1 DFIR - Socle : fonctions métier, droits par module, référentiels. Les comptes et rôles restent ceux de la plateforme."""
from django.contrib.auth.models import User
from django.db import models

FONCTIONS = [
    ("DFIR_DIRECTEUR", "Directeur de la DFIR"),
    ("DFIR_CHEF_FORMATION", "Chef de service Formation"),
    ("DFIR_CHEF_RECHERCHE", "Chef de service Recherche et Innovation"),
    ("DFIR_RESP_ASSISTANCE", "Responsable Assistance technique"),
    ("DFIR_CHARGE_ETUDES", "Chargé d'études"),
    ("DFIR_GESTIONNAIRE_FIN", "Gestionnaire financier"),
    ("DFIR_RESP_QUALITE", "Responsable qualité"),
    ("DFIR_FORMATEUR", "Formateur"),
    ("DFIR_EXPERT", "Expert"),
    ("DFIR_AGENT_ADMIN", "Agent administratif"),
    ("DFIR_ADMIN", "Administrateur fonctionnel DFIR"),
    ("DFIR_CONSULTATION_DG", "Direction générale (consultation)"),
]

MODULES = [
    ("FORMATIONS", "Formations"), ("FORMATEURS", "Formateurs et experts"), ("RECHERCHE", "Recherche et études"), ("INNOVATION", "Innovation et transfert"),
    ("ASSISTANCE", "Assistance technique"), ("PARTENARIATS", "Partenariats"), ("LMS", "Ressources pédagogiques et LMS"), ("QUALITE", "Qualité"),
    ("FINANCES", "Suivi financier"), ("GED", "Documents"), ("PILOTAGE", "Pilotage et rapports"), ("ADMINISTRATION", "Administration DFIR"),
]

NIVEAUX = [(0, "Aucun accès"), (1, "Consultation"), (2, "Saisie"), (3, "Validation"), (4, "Administration")]

TYPES_REFERENTIEL = [
    ("TYPE_FORMATION", "Types de formation"), ("DOMAINE_FORMATION", "Domaines de formation"), ("CATEGORIE_PRESTATION", "Catégories de prestations"),
    ("DOMAINE_RECHERCHE", "Domaines de recherche"), ("TYPE_PROJET", "Types de projets"), ("CATEGORIE_PARTENAIRE", "Catégories de partenaires"),
    ("TYPE_DOCUMENT", "Types de documents"), ("STATUT_DOSSIER", "Statuts des dossiers"), ("UNITE", "Unités de mesure"), ("SECTEUR_ACTIVITE", "Secteurs d'activité"),
    ("COMPETENCE", "Compétences des intervenants"),
]


class AffectationFonction(models.Model):
    """Fonction DFIR exercée par un agent (un agent peut en cumuler plusieurs)."""

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="fonctions_dfir")
    fonction = models.CharField(max_length=30, choices=FONCTIONS)
    service = models.ForeignKey("core.Service", on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    date_debut = models.DateField(null=True, blank=True)
    date_fin = models.DateField(null=True, blank=True)
    actif = models.BooleanField(default=True)
    attribue_par = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    cree_le = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["fonction", "user__last_name"]
        constraints = [models.UniqueConstraint(fields=["user", "fonction"], name="uniq_fonction_dfir")]


class DroitModule(models.Model):
    """Niveau d'accès d'une fonction à un module DFIR."""

    fonction = models.CharField(max_length=30, choices=FONCTIONS)
    module = models.CharField(max_length=20, choices=MODULES)
    niveau = models.PositiveSmallIntegerField(choices=NIVEAUX, default=0)

    class Meta:
        ordering = ["fonction", "module"]
        constraints = [models.UniqueConstraint(fields=["fonction", "module"], name="uniq_droit_dfir")]


class Referentiel(models.Model):
    type_referentiel = models.CharField(max_length=24, choices=TYPES_REFERENTIEL)
    code = models.CharField(max_length=40)
    libelle = models.CharField(max_length=200)
    description = models.CharField(max_length=255, blank=True)
    ordre = models.PositiveSmallIntegerField(default=0)
    actif = models.BooleanField(default=True)

    class Meta:
        ordering = ["type_referentiel", "ordre", "libelle"]
        constraints = [models.UniqueConstraint(fields=["type_referentiel", "code"], name="uniq_referentiel_dfir")]

    def __str__(self):  # pragma: no cover
        return self.libelle
