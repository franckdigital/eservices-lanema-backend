from django.utils import timezone
from rest_framework import serializers

from . import services
from .models import Avoir, BordereauTitres, Devis, Encaissement, LigneDevis, Prestation, Relance, Tarif, TitreRecette


def nom(u):
    return (u.get_full_name() or u.username) if u else None


class TarifSerializer(serializers.ModelSerializer):
    cree_par_nom = serializers.SerializerMethodField()

    class Meta:
        model = Tarif
        fields = ["id", "prestation", "date_effet", "montant_ht", "motif", "cree_par_nom", "created_at"]
        read_only_fields = ["id", "created_at"]

    def get_cree_par_nom(self, o):
        return nom(o.cree_par)

    def validate_montant_ht(self, v):
        if v < 0:
            raise serializers.ValidationError("Le tarif ne peut pas être négatif.")
        return v


class PrestationSerializer(serializers.ModelSerializer):
    direction_nom = serializers.CharField(source="direction.nom", read_only=True)
    categorie_libelle = serializers.CharField(source="get_categorie_display", read_only=True)
    compte_numero = serializers.CharField(source="compte.numero", read_only=True, default=None)
    tarif_actuel = serializers.SerializerMethodField()
    tva_effective = serializers.SerializerMethodField()

    class Meta:
        model = Prestation
        fields = ["id", "code", "libelle", "categorie", "categorie_libelle", "direction", "direction_nom", "unite", "tva_taux", "tva_effective", "compte",
                  "compte_numero", "actif", "tarif_actuel"]
        read_only_fields = ["id", "code"]

    def get_tarif_actuel(self, o):
        v = o.tarif_a()
        return str(v) if v is not None else None

    def get_tva_effective(self, o):
        return str(o.tva_taux if o.tva_taux is not None else services.tva_defaut())


class LigneDevisSerializer(serializers.ModelSerializer):
    class Meta:
        model = LigneDevis
        fields = ["id", "prestation", "libelle", "quantite", "prix_unitaire_ht", "remise_pct", "tva_taux", "montant_ht", "montant_tva"]


class LigneEntreeSerializer(serializers.Serializer):
    prestation = serializers.IntegerField(required=False, allow_null=True)
    libelle = serializers.CharField(required=False, allow_blank=True)
    quantite = serializers.DecimalField(max_digits=12, decimal_places=2, required=False, default=1)
    prix_unitaire_ht = serializers.DecimalField(max_digits=16, decimal_places=2, required=False, allow_null=True)
    remise_pct = serializers.DecimalField(max_digits=5, decimal_places=2, required=False, default=0)


class DevisSerializer(serializers.ModelSerializer):
    tiers_nom = serializers.CharField(source="tiers.raison_sociale", read_only=True)
    direction_nom = serializers.CharField(source="direction.nom", read_only=True)
    statut_libelle = serializers.CharField(source="get_statut_display", read_only=True)
    actions = serializers.SerializerMethodField()
    titre_numero = serializers.CharField(source="titre.numero", read_only=True, default=None)
    cree_par_nom = serializers.SerializerMethodField()
    lignes_saisie = LigneEntreeSerializer(many=True, write_only=True, required=False)

    class Meta:
        model = Devis
        fields = ["id", "numero", "exercice", "tiers", "tiers_nom", "direction", "direction_nom", "objet", "notes", "date_devis", "date_validite", "statut",
                  "statut_libelle", "montant_ht", "montant_remise", "montant_tva", "montant_ttc", "titre_numero", "motif_rejet", "cree_par_nom", "created_at",
                  "actions", "lignes_saisie"]
        read_only_fields = ["id", "numero", "statut", "montant_ht", "montant_remise", "montant_tva", "montant_ttc", "created_at", "date_devis"]
        extra_kwargs = {"exercice": {"required": False}}

    def get_actions(self, o):
        r = self.context.get("request")
        return services.actions_devis(r.user, o) if r else []

    def get_cree_par_nom(self, o):
        return nom(o.cree_par)


class DevisDetailSerializer(DevisSerializer):
    lignes = LigneDevisSerializer(many=True, read_only=True)

    class Meta(DevisSerializer.Meta):
        fields = DevisSerializer.Meta.fields + ["lignes"]


class EncaissementSerializer(serializers.ModelSerializer):
    mode_libelle = serializers.CharField(source="get_mode_display", read_only=True)
    saisi_par_nom = serializers.SerializerMethodField()
    titre_numero = serializers.CharField(source="titre.numero", read_only=True)
    tiers_nom = serializers.CharField(source="titre.tiers.raison_sociale", read_only=True)

    class Meta:
        model = Encaissement
        fields = ["id", "titre", "titre_numero", "tiers_nom", "montant", "date_encaissement", "mode", "mode_libelle", "reference", "est_acompte", "numero_recu",
                  "saisi_par_nom", "created_at"]

    def get_saisi_par_nom(self, o):
        return nom(o.saisi_par)


class AvoirSerializer(serializers.ModelSerializer):
    statut_libelle = serializers.CharField(source="get_statut_display", read_only=True)
    titre_numero = serializers.CharField(source="titre.numero", read_only=True)
    demandeur_nom = serializers.SerializerMethodField()

    class Meta:
        model = Avoir
        fields = ["id", "numero", "titre", "titre_numero", "montant", "motif", "statut", "statut_libelle", "demandeur_nom", "created_at"]

    def get_demandeur_nom(self, o):
        return nom(o.demandeur)


class RelanceSerializer(serializers.ModelSerializer):
    canal_libelle = serializers.CharField(source="get_canal_display", read_only=True)
    envoyee_par_nom = serializers.SerializerMethodField()

    class Meta:
        model = Relance
        fields = ["id", "niveau", "canal", "canal_libelle", "message", "envoyee_par_nom", "date_relance"]

    def get_envoyee_par_nom(self, o):
        return nom(o.envoyee_par)


class TitreSerializer(serializers.ModelSerializer):
    tiers_nom = serializers.CharField(source="tiers.raison_sociale", read_only=True)
    direction_nom = serializers.CharField(source="direction.nom", read_only=True)
    prestation_libelle = serializers.CharField(source="prestation.libelle", read_only=True, default=None)
    statut_libelle = serializers.CharField(source="get_statut_display", read_only=True)
    source_libelle = serializers.CharField(source="get_source_display", read_only=True)
    montant_net = serializers.DecimalField(max_digits=16, decimal_places=2, read_only=True)
    reste_a_encaisser = serializers.DecimalField(max_digits=16, decimal_places=2, read_only=True)
    en_retard_jours = serializers.SerializerMethodField()
    actions = serializers.SerializerMethodField()

    class Meta:
        model = TitreRecette
        fields = ["id", "numero", "source", "source_libelle", "exercice", "tiers", "tiers_nom", "direction", "direction_nom", "prestation", "prestation_libelle",
                  "libelle", "montant_ht", "montant_tva", "montant_ttc", "montant_avoirs", "montant_encaisse", "montant_net", "reste_a_encaisser", "date_emission",
                  "date_echeance", "statut", "statut_libelle", "acompte_autorise", "en_retard_jours", "actions", "created_at"]
        read_only_fields = ["id", "numero", "source", "statut", "montant_avoirs", "montant_encaisse", "montant_tva", "montant_ttc", "created_at", "date_emission"]
        extra_kwargs = {"exercice": {"required": False}, "date_echeance": {"required": False}}

    def get_en_retard_jours(self, o):
        if o.statut in services.ACTIFS and o.date_echeance and o.reste_a_encaisser > 0 and o.date_echeance < timezone.localdate():
            return (timezone.localdate() - o.date_echeance).days
        return 0

    def get_actions(self, o):
        r = self.context.get("request")
        return services.actions_titre(r.user, o) if r else []


class TitreDetailSerializer(TitreSerializer):
    encaissements = EncaissementSerializer(many=True, read_only=True)
    avoirs = AvoirSerializer(many=True, read_only=True)
    relances = RelanceSerializer(many=True, read_only=True)
    devis_numero = serializers.CharField(source="devis.numero", read_only=True, default=None)
    facture_numero = serializers.CharField(source="facture_labo.numero", read_only=True, default=None)
    bordereau_numero = serializers.CharField(source="bordereau.numero", read_only=True, default=None)
    motif_rejet = serializers.CharField(read_only=True)
    pris_en_charge_le = serializers.DateField(read_only=True)
    relance_suggeree = serializers.SerializerMethodField()

    class Meta(TitreSerializer.Meta):
        fields = TitreSerializer.Meta.fields + ["encaissements", "avoirs", "relances", "devis_numero", "facture_numero", "bordereau_numero", "motif_rejet",
                                                "pris_en_charge_le", "relance_suggeree"]

    def get_relance_suggeree(self, o):
        for r in services.relances_a_faire():
            if r["titre"].pk == o.pk:
                return {"niveau": r["niveau"], "jours_retard": r["jours_retard"], "message": r["message"]}
        return None


class BordereauSerializer(serializers.ModelSerializer):
    transmis_par_nom = serializers.SerializerMethodField()
    titres = serializers.SerializerMethodField()
    total = serializers.SerializerMethodField()

    class Meta:
        model = BordereauTitres
        fields = ["id", "numero", "exercice", "date_transmission", "observation", "transmis_par_nom", "titres", "total"]

    def get_transmis_par_nom(self, o):
        return nom(o.transmis_par)

    def get_titres(self, o):
        return [{"id": t.id, "numero": t.numero, "libelle": t.libelle, "tiers": t.tiers.raison_sociale, "statut": t.statut, "statut_libelle": t.get_statut_display(),
                 "montant": t.montant_net} for t in o.titres.select_related("tiers")]

    def get_total(self, o):
        return sum((t.montant_net for t in o.titres.all()), 0)
