from django.conf import settings
from django.db import models


class CompteEntreprise(models.Model):
    """Accès d'un contact d'entreprise au portail client de la DFIR. Un compte ne voit que les dossiers de son entreprise."""

    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="compte_entreprise_dfir")
    entreprise = models.ForeignKey("dfir_participants.EntrepriseDFIR", on_delete=models.CASCADE, related_name="comptes_portail")
    contact = models.ForeignKey("dfir_participants.ContactEntreprise", on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    actif = models.BooleanField(default=True)
    invite_par = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    invite_le = models.DateTimeField(auto_now_add=True)
    derniere_connexion = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["entreprise__nom", "user__last_name"]


class PartageClient(models.Model):
    """Devis ou document de la GED que la DFIR met à disposition d'une entreprise sur son portail."""

    entreprise = models.ForeignKey("dfir_participants.EntrepriseDFIR", on_delete=models.CASCADE, related_name="partages_portail")
    devis = models.ForeignKey("revenue.Devis", on_delete=models.CASCADE, null=True, blank=True, related_name="+")
    document = models.ForeignKey("core.Document", on_delete=models.CASCADE, null=True, blank=True, related_name="+")
    message = models.CharField(max_length=255, blank=True)
    partage_par = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]


class DemandePortail(models.Model):
    """Demande déposée par une entreprise depuis le portail ; elle suit ensuite le circuit ordinaire de la DFIR (formation ou assistance)."""

    entreprise = models.ForeignKey("dfir_participants.EntrepriseDFIR", on_delete=models.CASCADE, related_name="demandes_portail")
    compte = models.ForeignKey(CompteEntreprise, on_delete=models.SET_NULL, null=True, blank=True, related_name="demandes")
    demande_formation = models.OneToOneField("dfir_formations.DemandeFormation", on_delete=models.CASCADE, null=True, blank=True, related_name="origine_portail")
    demande_assistance = models.OneToOneField("dfir_assistance.DemandeAssistance", on_delete=models.CASCADE, null=True, blank=True, related_name="origine_portail")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
