from django.db import models


class CompteBancaire(models.Model):
    TYPE_CHOICES = [
        ("BANQUE", "Compte bancaire"),
        ("TRESOR", "Compte du Trésor"),
        ("MOBILE_MONEY", "Mobile money"),
        ("AUTRE", "Autre compte financier"),
    ]

    nom_banque = models.CharField(max_length=255)
    numero_compte = models.CharField(max_length=100, unique=True)
    intitule = models.CharField(max_length=255, blank=True)
    solde_initial = models.DecimalField(max_digits=16, decimal_places=2, default=0)
    actif = models.BooleanField(default=True)
    # Lot 5 : référencement des comptes financiers
    type_compte = models.CharField(max_length=15, choices=TYPE_CHOICES, default="BANQUE")
    devise = models.CharField(max_length=10, default="XOF")
    compte_comptable = models.ForeignKey(
        "comptabilite_ecritures.CompteComptable", on_delete=models.SET_NULL, null=True, blank=True, related_name="+",
        help_text="Compte SYSCOHADA de classe 5 (ex. 521 banques, 571 caisse)",
    )
    seuil_alerte = models.DecimalField(max_digits=16, decimal_places=2, null=True, blank=True, help_text="Alerte si le solde passe sous ce seuil")
    date_ouverture = models.DateField(null=True, blank=True)
    observations = models.TextField(blank=True)

    class Meta:
        ordering = ["nom_banque"]

    def __str__(self) -> str:  # pragma: no cover
        return f"{self.nom_banque} - {self.numero_compte}"


class MouvementBancaire(models.Model):
    TYPE_CHOICES = [
        ("CREDIT", "Crédit"),
        ("DEBIT", "Débit"),
    ]

    compte = models.ForeignKey(CompteBancaire, on_delete=models.CASCADE, related_name="mouvements")
    type_mouvement = models.CharField(max_length=10, choices=TYPE_CHOICES)
    montant = models.DecimalField(max_digits=16, decimal_places=2, default=0)
    date_mouvement = models.DateField()
    libelle = models.CharField(max_length=255, blank=True)
    rapproche = models.BooleanField(default=False)
    # Lot 5 : traçabilité des mouvements
    reference = models.CharField(max_length=100, blank=True)
    source = models.CharField(max_length=20, default="MANUEL", help_text="MANUEL, ENCAISSEMENT, PAIEMENT, IMPORT, VIREMENT_INTERNE")
    saisi_par = models.ForeignKey("auth.User", on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True, null=True)

    class Meta:
        ordering = ["-date_mouvement"]

    def __str__(self) -> str:  # pragma: no cover
        return f"{self.compte.numero_compte} - {self.type_mouvement} {self.montant}"


class RapprochementBancaire(models.Model):
    compte = models.ForeignKey(CompteBancaire, on_delete=models.CASCADE, related_name="rapprochements")
    date_rapprochement = models.DateField(auto_now_add=True)
    solde_releve = models.DecimalField(max_digits=16, decimal_places=2, default=0)
    solde_comptable = models.DecimalField(max_digits=16, decimal_places=2, default=0)
    ecart = models.DecimalField(max_digits=16, decimal_places=2, default=0)
    valide = models.BooleanField(default=False)

    class Meta:
        ordering = ["-date_rapprochement"]

    def __str__(self) -> str:  # pragma: no cover
        return f"Rapprochement {self.compte.numero_compte} - {self.date_rapprochement}"
