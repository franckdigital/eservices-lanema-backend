from django.db import models

from dfir_assistance.models import MissionAssistance
from dfir_formations.models import SessionFormation
from dfir_participants.models import EntrepriseDFIR
from dfir_recherche.models import ProjetRecherche


class FactureDFIR(models.Model):
    TYPE_CHOICES = [
        ("FORMATION", "Formation"),
        ("ASSISTANCE", "Assistance technique"),
        ("RECHERCHE", "Recherche"),
    ]
    STATUT_CHOICES = [
        ("EMISE", "Émise"),
        ("PAYEE", "Payée"),
        ("IMPAYEE", "Impayée"),
    ]

    reference = models.CharField(max_length=50, unique=True)
    type_prestation = models.CharField(max_length=15, choices=TYPE_CHOICES, default="FORMATION")
    session = models.ForeignKey(
        SessionFormation, on_delete=models.SET_NULL, null=True, blank=True, related_name="factures"
    )
    mission = models.ForeignKey(
        MissionAssistance, on_delete=models.SET_NULL, null=True, blank=True, related_name="factures"
    )
    projet_recherche = models.ForeignKey(
        ProjetRecherche, on_delete=models.SET_NULL, null=True, blank=True, related_name="factures"
    )
    entreprise = models.ForeignKey(EntrepriseDFIR, on_delete=models.CASCADE, related_name="factures_dfir")
    montant_ht = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    montant_ttc = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    statut = models.CharField(max_length=10, choices=STATUT_CHOICES, default="EMISE")
    date_emission = models.DateField(auto_now_add=True)
    date_paiement = models.DateField(null=True, blank=True)

    class Meta:
        ordering = ["-date_emission"]

    def __str__(self) -> str:  # pragma: no cover
        return self.reference


# ====================================================================== Lot 10 DFIR : suivi financier (lecture du système financier)
class LienFinancierDFIR(models.Model):
    """Rattache un document du système financier (devis, titre de recettes, dossier de dépense) à une activité de la DFIR.
    Les montants restent ceux du système financier : aucune saisie en double. Les vacations (Lot 3) et frais de mission (Lot 6)
    sont rattachés automatiquement, sans lien stocké."""

    session = models.ForeignKey(SessionFormation, on_delete=models.CASCADE, null=True, blank=True, related_name="liens_financiers")
    demande_formation = models.ForeignKey("dfir_formations.DemandeFormation", on_delete=models.CASCADE, null=True, blank=True, related_name="liens_financiers")
    mission = models.ForeignKey(MissionAssistance, on_delete=models.CASCADE, null=True, blank=True, related_name="liens_financiers")
    demande_assistance = models.ForeignKey("dfir_assistance.DemandeAssistance", on_delete=models.CASCADE, null=True, blank=True, related_name="liens_financiers")
    projet_recherche = models.ForeignKey(ProjetRecherche, on_delete=models.CASCADE, null=True, blank=True, related_name="liens_financiers")
    projet_innovation = models.ForeignKey("dfir_innovation.ProjetInnovation", on_delete=models.CASCADE, null=True, blank=True, related_name="liens_financiers")
    devis = models.ForeignKey("revenue.Devis", on_delete=models.CASCADE, null=True, blank=True, related_name="liens_dfir")
    titre = models.ForeignKey("revenue.TitreRecette", on_delete=models.CASCADE, null=True, blank=True, related_name="liens_dfir")
    dossier = models.ForeignKey("expenses.DossierDepense", on_delete=models.CASCADE, null=True, blank=True, related_name="liens_dfir")
    part_pct = models.DecimalField(max_digits=5, decimal_places=2, default=100, help_text="Part du document imputée à l'activité")
    cree_par = models.ForeignKey("auth.User", on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]


class PropositionTarif(models.Model):
    """Tarif proposé par la DFIR ; validé par le directeur de la DFIR puis la DAAF (circuit DFIR_TARIF) avant d'entrer au catalogue."""

    STATUTS = [("EN_VALIDATION", "En validation"), ("VALIDEE", "Validée"), ("REJETEE", "Rejetée")]

    prestation = models.ForeignKey("revenue.Prestation", on_delete=models.SET_NULL, null=True, blank=True, related_name="propositions_dfir")
    nouvelle_prestation = models.CharField(max_length=255, blank=True, help_text="Libellé d'une prestation à créer au catalogue")
    categorie = models.CharField(max_length=15, blank=True)
    unite = models.CharField(max_length=40, blank=True)
    montant_ht = models.DecimalField(max_digits=16, decimal_places=2)
    date_effet = models.DateField()
    justification = models.TextField()
    statut = models.CharField(max_length=15, choices=STATUTS, default="EN_VALIDATION")
    motif = models.TextField(blank=True)
    instance_validation = models.ForeignKey("workflow.InstanceValidation", on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    tarif = models.ForeignKey("revenue.Tarif", on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    propose_par = models.ForeignKey("auth.User", on_delete=models.SET_NULL, null=True, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
