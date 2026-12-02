from decimal import Decimal

from rest_framework import serializers

from .models import BudgetVersion, Dotation, LigneBudgetaire, MouvementExecution, PropositionBudgetaire, VirementCredit
from .services import total_version


def nom(u):
    return (u.get_full_name() or u.username) if u else None


class LigneSerializer(serializers.ModelSerializer):
    direction_nom = serializers.CharField(source="direction.nom", read_only=True)
    service_nom = serializers.CharField(source="service.nom", read_only=True, default=None)
    compte_numero = serializers.CharField(source="compte.numero", read_only=True, default=None)

    class Meta:
        model = LigneBudgetaire
        fields = ["id", "exercice", "code", "libelle", "direction", "direction_nom", "service", "service_nom", "nature", "compte", "compte_numero", "actif"]
        read_only_fields = ["id", "code"]

    def validate(self, attrs):
        ex = attrs.get("exercice") or getattr(self.instance, "exercice", None)
        if ex and ex.statut in ("CLOS", "VERROUILLE"):
            raise serializers.ValidationError("Cet exercice est clos : aucune ligne ne peut être créée ou modifiée.")
        return attrs


class DotationSerializer(serializers.ModelSerializer):
    ligne_code = serializers.CharField(source="ligne.code", read_only=True)
    ligne_libelle = serializers.CharField(source="ligne.libelle", read_only=True)
    direction_nom = serializers.CharField(source="ligne.direction.nom", read_only=True)
    nature = serializers.CharField(source="ligne.nature", read_only=True)

    class Meta:
        model = Dotation
        fields = ["id", "version", "ligne", "ligne_code", "ligne_libelle", "direction_nom", "nature", "montant"]

    def validate(self, attrs):
        v = attrs.get("version") or self.instance.version
        l = attrs.get("ligne") or self.instance.ligne
        if v.statut != "BROUILLON":
            raise serializers.ValidationError("Les dotations ne sont modifiables que sur un budget en brouillon.")
        if l.exercice_id != v.exercice_id:
            raise serializers.ValidationError("La ligne n'appartient pas à l'exercice de ce budget.")
        if attrs.get("montant", Decimal("0")) < 0:
            raise serializers.ValidationError({"montant": "Le montant ne peut pas être négatif."})
        return attrs


class VersionSerializer(serializers.ModelSerializer):
    exercice_code = serializers.CharField(source="exercice.code", read_only=True)
    type_libelle = serializers.CharField(source="get_type_budget_display", read_only=True)
    statut_libelle = serializers.CharField(source="get_statut_display", read_only=True)
    total = serializers.SerializerMethodField()
    nb_lignes = serializers.SerializerMethodField()
    cree_par_nom = serializers.SerializerMethodField()

    class Meta:
        model = BudgetVersion
        fields = ["id", "exercice", "exercice_code", "numero", "type_budget", "type_libelle", "libelle", "motif", "statut", "statut_libelle",
                  "instance_validation", "total", "nb_lignes", "cree_par_nom", "created_at", "date_validation"]
        read_only_fields = ["id", "numero", "statut", "instance_validation", "created_at", "date_validation"]

    def get_total(self, o):
        return str(total_version(o))

    def get_nb_lignes(self, o):
        return o.dotations.count()

    def get_cree_par_nom(self, o):
        return nom(o.cree_par)


class PropositionSerializer(serializers.ModelSerializer):
    direction_nom = serializers.CharField(source="direction.nom", read_only=True)
    statut_libelle = serializers.CharField(source="get_statut_display", read_only=True)
    soumis_par_nom = serializers.SerializerMethodField()
    compte_numero = serializers.CharField(source="compte.numero", read_only=True, default=None)

    class Meta:
        model = PropositionBudgetaire
        fields = ["id", "exercice", "direction", "direction_nom", "service", "libelle", "nature", "compte", "compte_numero", "montant_demande",
                  "justification", "statut", "statut_libelle", "montant_arbitre", "commentaire_arbitrage", "soumis_par_nom", "ligne", "created_at"]
        read_only_fields = ["id", "statut", "montant_arbitre", "commentaire_arbitrage", "ligne", "created_at"]

    def get_soumis_par_nom(self, o):
        return nom(o.soumis_par)

    def validate_montant_demande(self, v):
        if v <= 0:
            raise serializers.ValidationError("Le montant demandé doit être strictement positif.")
        return v

    def validate(self, attrs):
        ex = attrs.get("exercice") or getattr(self.instance, "exercice", None)
        if ex and ex.statut in ("CLOS", "VERROUILLE"):
            raise serializers.ValidationError("Cet exercice est clos.")
        if self.instance and self.instance.statut != "SOUMISE":
            raise serializers.ValidationError("Une proposition déjà arbitrée ne peut plus être modifiée.")
        return attrs


class VirementSerializer(serializers.ModelSerializer):
    source_code = serializers.CharField(source="ligne_source.code", read_only=True)
    source_libelle = serializers.CharField(source="ligne_source.libelle", read_only=True)
    cible_code = serializers.CharField(source="ligne_cible.code", read_only=True)
    cible_libelle = serializers.CharField(source="ligne_cible.libelle", read_only=True)
    statut_libelle = serializers.CharField(source="get_statut_display", read_only=True)
    demandeur_nom = serializers.SerializerMethodField()

    class Meta:
        model = VirementCredit
        fields = ["id", "exercice", "ligne_source", "source_code", "source_libelle", "ligne_cible", "cible_code", "cible_libelle", "montant", "motif",
                  "statut", "statut_libelle", "instance_validation", "demandeur_nom", "created_at", "applique_le"]
        read_only_fields = ["id", "statut", "instance_validation", "created_at", "applique_le"]

    def get_demandeur_nom(self, o):
        return nom(o.demandeur)


class MouvementSerializer(serializers.ModelSerializer):
    ligne_code = serializers.CharField(source="ligne.code", read_only=True)
    ligne_libelle = serializers.CharField(source="ligne.libelle", read_only=True)
    type_libelle = serializers.CharField(source="get_type_mouvement_display", read_only=True)
    saisi_par_nom = serializers.SerializerMethodField()

    class Meta:
        model = MouvementExecution
        fields = ["id", "ligne", "ligne_code", "ligne_libelle", "type_mouvement", "type_libelle", "montant", "date_mouvement", "reference", "libelle",
                  "saisi_par_nom", "created_at"]
        read_only_fields = ["id", "created_at"]

    def get_saisi_par_nom(self, o):
        return nom(o.saisi_par)
