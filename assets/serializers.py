from django.utils import timezone
from rest_framework import serializers

from . import services
from .models import (
    CategorieImmobilisation, Depreciation, Immobilisation, Inventaire, LigneAmortissement, LigneInventaire, Localisation, Maintenance, Mouvement, PieceImmobilisation,
    SortiePatrimoine,
)


def nom(u):
    return (u.get_full_name() or u.username) if u else None


class CategorieSerializer(serializers.ModelSerializer):
    compte_immobilisation_numero = serializers.CharField(source="compte_immobilisation.numero", read_only=True, default=None)
    compte_amortissement_numero = serializers.CharField(source="compte_amortissement.numero", read_only=True, default=None)
    compte_dotation_numero = serializers.CharField(source="compte_dotation.numero", read_only=True, default=None)
    nombre = serializers.IntegerField(source="immobilisations.count", read_only=True)

    class Meta:
        model = CategorieImmobilisation
        fields = ["id", "code", "libelle", "prefixe", "compte_immobilisation", "compte_immobilisation_numero", "compte_amortissement", "compte_amortissement_numero", "compte_dotation",
                  "compte_dotation_numero", "amortissable", "duree_ans", "actif", "nombre"]


class LocalisationSerializer(serializers.ModelSerializer):
    chemin = serializers.CharField(read_only=True)
    type_libelle = serializers.CharField(source="get_type_localisation_display", read_only=True)

    class Meta:
        model = Localisation
        fields = ["id", "code", "libelle", "type_localisation", "type_libelle", "parent", "chemin", "actif"]


class MouvementSerializer(serializers.ModelSerializer):
    type_libelle = serializers.CharField(source="get_type_mouvement_display", read_only=True)
    direction_nom = serializers.CharField(source="direction.nom", read_only=True, default=None)
    localisation_nom = serializers.SerializerMethodField()
    responsable_nom = serializers.SerializerMethodField()
    par_nom = serializers.SerializerMethodField()

    class Meta:
        model = Mouvement
        fields = ["id", "type_mouvement", "type_libelle", "date_mouvement", "direction_nom", "localisation_nom", "responsable_nom", "depuis", "motif", "par_nom"]

    def get_localisation_nom(self, o):
        return o.localisation.chemin() if o.localisation else None

    def get_responsable_nom(self, o):
        return nom(o.responsable)

    def get_par_nom(self, o):
        return nom(o.par)


class MaintenanceSerializer(serializers.ModelSerializer):
    type_libelle = serializers.CharField(source="get_type_maintenance_display", read_only=True)
    statut_libelle = serializers.CharField(source="get_statut_display", read_only=True)
    bien_numero = serializers.CharField(source="immobilisation.numero", read_only=True)
    bien_designation = serializers.CharField(source="immobilisation.designation", read_only=True)
    prestataire_nom = serializers.CharField(source="prestataire.raison_sociale", read_only=True, default=None)
    en_retard = serializers.SerializerMethodField()

    class Meta:
        model = Maintenance
        fields = ["id", "immobilisation", "bien_numero", "bien_designation", "type_maintenance", "type_libelle", "statut", "statut_libelle", "date_prevue", "date_debut", "date_fin",
                  "prestataire", "prestataire_nom", "description", "cout", "periodicite_jours", "en_retard"]
        read_only_fields = ["id", "statut", "date_debut", "date_fin", "cout"]

    def get_en_retard(self, o):
        return o.statut == "PLANIFIEE" and o.date_prevue < timezone.localdate()


class DepreciationSerializer(serializers.ModelSerializer):
    class Meta:
        model = Depreciation
        fields = ["id", "date_constat", "montant", "motif"]


class PieceSerializer(serializers.ModelSerializer):
    type_libelle = serializers.CharField(source="get_type_piece_display", read_only=True)
    ajoute_par_nom = serializers.SerializerMethodField()

    class Meta:
        model = PieceImmobilisation
        fields = ["id", "type_piece", "type_libelle", "libelle", "fichier", "ajoute_par_nom", "ajoute_le"]

    def get_ajoute_par_nom(self, o):
        return nom(o.ajoute_par)


class SortieSerializer(serializers.ModelSerializer):
    type_libelle = serializers.CharField(source="get_type_sortie_display", read_only=True)
    statut_libelle = serializers.CharField(source="get_statut_display", read_only=True)
    bien_numero = serializers.CharField(source="immobilisation.numero", read_only=True)
    bien_designation = serializers.CharField(source="immobilisation.designation", read_only=True)
    demande_par_nom = serializers.SerializerMethodField()
    ecriture_numero = serializers.CharField(source="ecriture.numero", read_only=True, default=None)

    class Meta:
        model = SortiePatrimoine
        fields = ["id", "immobilisation", "bien_numero", "bien_designation", "type_sortie", "type_libelle", "date_sortie", "motif", "valeur_cession", "acquereur", "statut", "statut_libelle",
                  "vnc_sortie", "demande_par_nom", "ecriture_numero", "cree_le"]
        read_only_fields = ["id", "statut", "vnc_sortie", "cree_le"]

    def get_demande_par_nom(self, o):
        return nom(o.demande_par)


class ImmobilisationSerializer(serializers.ModelSerializer):
    categorie_libelle = serializers.CharField(source="categorie.libelle", read_only=True)
    statut_libelle = serializers.CharField(source="get_statut_display", read_only=True)
    direction_nom = serializers.CharField(source="direction.nom", read_only=True, default=None)
    localisation_nom = serializers.SerializerMethodField()
    responsable_nom = serializers.SerializerMethodField()
    fournisseur_nom = serializers.CharField(source="fournisseur.raison_sociale", read_only=True, default=None)
    marche_numero = serializers.CharField(source="marche.numero", read_only=True, default=None)
    depense_numero = serializers.CharField(source="dossier_depense.numero", read_only=True, default=None)
    vnc = serializers.SerializerMethodField()
    amortissements = serializers.SerializerMethodField()
    actions = serializers.SerializerMethodField()

    class Meta:
        model = Immobilisation
        fields = ["id", "numero", "designation", "categorie", "categorie_libelle", "description", "marque", "modele", "numero_serie", "statut", "statut_libelle", "date_acquisition",
                  "date_mise_en_service", "valeur_acquisition", "valeur_residuelle", "duree_ans", "fournisseur", "fournisseur_nom", "marche", "marche_numero", "dossier_depense", "depense_numero",
                  "direction", "direction_nom", "service", "localisation", "localisation_nom", "responsable", "responsable_nom", "garantie_fin", "garantie_conditions", "date_sortie", "vnc",
                  "amortissements", "actions"]
        read_only_fields = ["id", "numero", "statut", "date_sortie", "dossier_depense"]
        extra_kwargs = {"date_mise_en_service": {"required": False}, "valeur_residuelle": {"required": False}}

    def get_localisation_nom(self, o):
        return o.localisation.chemin() if o.localisation else None

    def get_responsable_nom(self, o):
        return nom(o.responsable)

    def get_vnc(self, o):
        return services.vnc(o)

    def get_amortissements(self, o):
        return services.amortissement_cumule(o, timezone.localdate())

    def get_actions(self, o):
        r = self.context.get("request")
        return services.actions_possibles(r.user, o) if r else []


class LigneAmortissementSerializer(serializers.ModelSerializer):
    bien_numero = serializers.CharField(source="immobilisation.numero", read_only=True)
    bien_designation = serializers.CharField(source="immobilisation.designation", read_only=True)
    categorie = serializers.CharField(source="immobilisation.categorie.libelle", read_only=True)
    statut_libelle = serializers.CharField(source="get_statut_display", read_only=True)
    ecriture_numero = serializers.CharField(source="ecriture.numero", read_only=True, default=None)

    class Meta:
        model = LigneAmortissement
        fields = ["id", "bien_numero", "bien_designation", "categorie", "dotation", "cumul", "vnc", "statut", "statut_libelle", "ecriture_numero"]


class ImmobilisationDetailSerializer(ImmobilisationSerializer):
    mouvements = MouvementSerializer(many=True, read_only=True)
    maintenances = MaintenanceSerializer(many=True, read_only=True)
    depreciations = DepreciationSerializer(many=True, read_only=True)
    pieces = PieceSerializer(many=True, read_only=True)
    sorties = SortieSerializer(many=True, read_only=True)
    plan = serializers.SerializerMethodField()
    fin_amortissement = serializers.SerializerMethodField()

    class Meta(ImmobilisationSerializer.Meta):
        fields = ImmobilisationSerializer.Meta.fields + ["mouvements", "maintenances", "depreciations", "pieces", "sorties", "plan", "fin_amortissement"]

    def get_plan(self, o):
        return services.plan_amortissement(o)

    def get_fin_amortissement(self, o):
        return services.fin_amortissement(o)


class LigneInventaireSerializer(serializers.ModelSerializer):
    bien_numero = serializers.CharField(source="immobilisation.numero", read_only=True)
    bien_designation = serializers.CharField(source="immobilisation.designation", read_only=True)
    localisation_attendue = serializers.SerializerMethodField()
    localisation_constatee_nom = serializers.SerializerMethodField()
    constat_libelle = serializers.CharField(source="get_constat_display", read_only=True)
    verifie_par_nom = serializers.SerializerMethodField()

    class Meta:
        model = LigneInventaire
        fields = ["id", "immobilisation", "bien_numero", "bien_designation", "localisation_attendue", "constat", "constat_libelle", "localisation_constatee", "localisation_constatee_nom",
                  "observation", "verifie_par_nom", "verifie_le", "regularise"]

    def get_localisation_attendue(self, o):
        return o.immobilisation.localisation.chemin() if o.immobilisation.localisation else None

    def get_localisation_constatee_nom(self, o):
        return o.localisation_constatee.chemin() if o.localisation_constatee else None

    def get_verifie_par_nom(self, o):
        return nom(o.verifie_par)


class InventaireSerializer(serializers.ModelSerializer):
    statut_libelle = serializers.CharField(source="get_statut_display", read_only=True)
    direction_nom = serializers.CharField(source="direction.nom", read_only=True, default=None)
    localisation_nom = serializers.SerializerMethodField()
    resume = serializers.SerializerMethodField()

    class Meta:
        model = Inventaire
        fields = ["id", "libelle", "date_inventaire", "exercice", "direction", "direction_nom", "localisation", "localisation_nom", "statut", "statut_libelle", "clos_le", "resume"]
        read_only_fields = ["id", "statut", "clos_le"]
        extra_kwargs = {"exercice": {"required": False}}

    def get_localisation_nom(self, o):
        return o.localisation.chemin() if o.localisation else None

    def get_resume(self, o):
        return services.resume_inventaire(o)
