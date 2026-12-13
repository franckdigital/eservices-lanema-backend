"""Circuit des résultats du laboratoire (lot A8) : registre d'entrée, demandes de complément à la réception, validation des résultats
(technicien, chef de service, sous-directeur) et envoi des rapports d'essai au client.

S'appuie sur la fiche d'exécution des travaux (qualite.FicheExecutionTravaux / FETLaboratoire) et sur le rapport d'essai officiel
(qualite.RapportEssaiLabo, dont la page de garde est éditée par la réception ou le secrétariat)."""
from django.conf import settings
from django.db import models

User = settings.AUTH_USER_MODEL


class EntreeRegistre(models.Model):
    """Registre du laboratoire : une entrée par fiche d'exécution reçue par un service, avec les informations du client et de la FET au moment de la réception."""
    numero = models.CharField(max_length=40, unique=True)
    suivi = models.OneToOneField("qualite.FETLaboratoire", on_delete=models.CASCADE, related_name="registre")
    fiche = models.ForeignKey("qualite.FicheExecutionTravaux", on_delete=models.CASCADE, related_name="entrees_registre")
    service = models.ForeignKey("laboratoires.Laboratoire", on_delete=models.PROTECT, related_name="entrees_registre")
    date_entree = models.DateTimeField()
    receptionne_par = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    client_raison_sociale = models.CharField(max_length=255, blank=True)
    code_client = models.CharField(max_length=40, blank=True)
    client_contact = models.CharField(max_length=255, blank=True)
    demande_numero = models.CharField(max_length=60, blank=True)
    nature_objet = models.CharField(max_length=120, blank=True)
    delai_realisation = models.CharField(max_length=255, blank=True)
    echantillons = models.JSONField(default=list, blank=True, help_text="Échantillons confiés au service, tels que transcrits sur la FET")
    acceptation = models.CharField(max_length=20, blank=True)
    reserves = models.TextField(blank=True)
    observations = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-date_entree", "-id"]

    def __str__(self):
        return self.numero


class DemandeComplement(models.Model):
    """Le laboratoire recontacte la réception : erreur ou information manquante sur la fiche d'exécution des travaux."""
    TYPES = [("ERREUR", "Erreur sur la FET"), ("COMPLEMENT", "Complément d'information")]
    STATUTS = [("OUVERTE", "En attente de la réception"), ("REPONDUE", "Répondue"), ("CLOTUREE", "Clôturée")]

    numero = models.CharField(max_length=30, unique=True)
    fiche = models.ForeignKey("qualite.FicheExecutionTravaux", on_delete=models.CASCADE, related_name="demandes_complement")
    service = models.ForeignKey("laboratoires.Laboratoire", on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    echantillon = models.ForeignKey("qualite.Echantillon", on_delete=models.SET_NULL, null=True, blank=True, related_name="demandes_complement")
    type_demande = models.CharField(max_length=10, choices=TYPES, default="COMPLEMENT")
    objet = models.CharField(max_length=255)
    message = models.TextField()
    statut = models.CharField(max_length=10, choices=STATUTS, default="OUVERTE")
    demandee_par = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    reponse = models.TextField(blank=True)
    repondue_par = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    repondue_le = models.DateTimeField(null=True, blank=True)
    cloturee_par = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    cloturee_le = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]


class ValidationResultats(models.Model):
    """Validation des résultats d'une FET par service : le technicien soumet, le chef de service vérifie, le sous-directeur valide
    et transmet le rapport à la réception ou au secrétariat pour l'édition de la page de garde."""
    STATUTS = [("EN_PREPARATION", "Analyses en cours"), ("A_VERIFIER", "À vérifier (chef de service)"), ("A_VALIDER", "À valider (sous-directeur)"),
               ("VALIDE", "Validé - transmis pour la page de garde"), ("A_CORRIGER", "Renvoyé au technicien pour correction")]
    DESTINATAIRES = [("RECEPTION", "Service réception"), ("SECRETAIRE", "Secrétariat")]

    suivi = models.OneToOneField("qualite.FETLaboratoire", on_delete=models.CASCADE, related_name="validation")
    statut = models.CharField(max_length=15, choices=STATUTS, default="EN_PREPARATION")
    soumis_par = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    soumis_le = models.DateTimeField(null=True, blank=True)
    verifie_par = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    verifie_le = models.DateTimeField(null=True, blank=True)
    valide_par = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    valide_le = models.DateTimeField(null=True, blank=True)
    destinataire_edition = models.CharField(max_length=10, choices=DESTINATAIRES, blank=True)
    motif_renvoi = models.TextField(blank=True)
    updated_at = models.DateTimeField(auto_now=True)


class EtapeValidation(models.Model):
    ACTIONS = [("SOUMISSION", "Soumis au chef de service"), ("VERIFICATION", "Vérifié par le chef de service"), ("VALIDATION", "Validé par le sous-directeur"),
               ("RENVOI", "Renvoyé pour correction")]

    validation = models.ForeignKey(ValidationResultats, on_delete=models.CASCADE, related_name="etapes")
    action = models.CharField(max_length=12, choices=ACTIONS)
    auteur = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    commentaire = models.TextField(blank=True)
    date_heure = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["date_heure", "id"]


class EnvoiRapport(models.Model):
    CANAUX = [("ESPACE", "Espace client"), ("EMAIL", "E-mail"), ("WHATSAPP", "WhatsApp")]

    rapport = models.ForeignKey("qualite.RapportEssaiLabo", on_delete=models.CASCADE, related_name="envois")
    canal = models.CharField(max_length=10, choices=CANAUX)
    destinataires = models.JSONField(default=list, blank=True)
    sujet = models.CharField(max_length=255, blank=True)
    succes = models.BooleanField(default=True)
    erreur = models.TextField(blank=True)
    envoye_par = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    date_heure = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-date_heure"]
