from rest_framework import serializers

from . import services
from .models import DepenseRecurrente, DossierDepense, HistoriqueDossier, PieceDossier, TransmissionAC


def nom(u):
    return (u.get_full_name() or u.username) if u else None


class PieceSerializer(serializers.ModelSerializer):
    type_libelle = serializers.CharField(source="get_type_piece_display", read_only=True)
    ajoute_par_nom = serializers.SerializerMethodField()
    url = serializers.SerializerMethodField()

    class Meta:
        model = PieceDossier
        fields = ["id", "type_piece", "type_libelle", "libelle", "url", "ajoute_par_nom", "created_at"]

    def get_ajoute_par_nom(self, o):
        return nom(o.ajoute_par)

    def get_url(self, o):
        request = self.context.get("request")
        return request.build_absolute_uri(o.fichier.url) if request and o.fichier else None


class HistoriqueSerializer(serializers.ModelSerializer):
    acteur_nom = serializers.SerializerMethodField()

    class Meta:
        model = HistoriqueDossier
        fields = ["id", "action", "libelle", "acteur_nom", "commentaire", "created_at"]

    def get_acteur_nom(self, o):
        return nom(o.acteur)


class DossierSerializer(serializers.ModelSerializer):
    """Liste et création : champs du besoin ; les étapes se pilotent par l'action `agir`."""

    type_libelle = serializers.CharField(source="get_type_depense_display", read_only=True)
    statut_libelle = serializers.CharField(source="get_statut_display", read_only=True)
    direction_nom = serializers.CharField(source="direction.nom", read_only=True)
    demandeur_nom = serializers.SerializerMethodField()
    ligne_code = serializers.CharField(source="ligne.code", read_only=True, default=None)
    fournisseur_nom = serializers.CharField(source="fournisseur.raison_sociale", read_only=True, default=None)
    marche_numero = serializers.CharField(source="marche.numero", read_only=True, default=None)
    actions = serializers.SerializerMethodField()

    class Meta:
        model = DossierDepense
        fields = [
            "id", "numero", "type_depense", "type_libelle", "objet", "description", "justification", "exercice", "direction", "direction_nom", "service",
            "demandeur", "demandeur_nom", "montant_estime", "ligne", "ligne_code", "marche", "marche_numero", "statut", "statut_libelle", "fournisseur", "fournisseur_nom",
            "montant_engage", "montant_liquide", "montant_ordonnance", "montant_paye", "created_at", "actions",
        ]
        read_only_fields = ["id", "numero", "demandeur", "statut", "montant_engage", "montant_liquide", "montant_ordonnance", "montant_paye", "created_at", "fournisseur"]
        extra_kwargs = {"exercice": {"required": False}, "direction": {"required": False}}

    def get_demandeur_nom(self, o):
        return nom(o.demandeur)

    def get_actions(self, o):
        request = self.context.get("request")
        return services.actions_possibles(request.user, o) if request else []


class DossierDetailSerializer(DossierSerializer):
    historique = HistoriqueSerializer(many=True, read_only=True)
    pieces = PieceSerializer(many=True, read_only=True)
    frise = serializers.SerializerMethodField()
    controle_budgetaire = serializers.SerializerMethodField()
    transmission_numero = serializers.CharField(source="transmission.numero", read_only=True, default=None)
    instance_validation_id = serializers.IntegerField(source="instance_validation.id", read_only=True, default=None)

    class Meta(DossierSerializer.Meta):
        fields = DossierSerializer.Meta.fields + [
            "historique", "pieces", "frise", "controle_budgetaire", "numero_engagement", "engage_le", "reference_commande", "date_commande",
            "date_livraison_prevue", "service_fait_le", "service_fait_montant", "service_fait_commentaire", "facture_numero", "facture_date",
            "liquide_le", "numero_ordonnancement", "ordonnance_le", "transmission_numero", "pris_en_charge_le", "motif_rejet", "reference_paiement",
            "date_paiement", "instance_validation_id",
        ]

    def get_frise(self, o):
        rang = services.RANG.get(o.statut, 1)
        etapes = [{"code": c, "libelle": l, "etat": "fait" if i + 1 < rang else "courant" if i + 1 == rang else "a_venir"} for i, (c, l) in enumerate(services.ETAPES)]
        if o.statut == "PAYE":
            for e in etapes:
                e["etat"] = "fait"
        if o.type_depense not in services.AVEC_COMMANDE:
            etapes[4]["etat"] = "non_applicable"
        return etapes

    def get_controle_budgetaire(self, o):
        return services.controle_budgetaire(o) if o.statut in ("BROUILLON", "EN_VALIDATION", "VALIDE", "REJETE") else None


class TransmissionSerializer(serializers.ModelSerializer):
    transmis_par_nom = serializers.SerializerMethodField()
    dossiers = serializers.SerializerMethodField()
    total = serializers.SerializerMethodField()

    class Meta:
        model = TransmissionAC
        fields = ["id", "numero", "exercice", "date_transmission", "observation", "transmis_par_nom", "dossiers", "total", "created_at"]

    def get_transmis_par_nom(self, o):
        return nom(o.transmis_par)

    def get_dossiers(self, o):
        return [{"id": d.id, "numero": d.numero, "objet": d.objet, "statut": d.statut, "statut_libelle": d.get_statut_display(),
                 "montant": d.montant_ordonnance} for d in o.dossiers.all()]

    def get_total(self, o):
        return sum((d.montant_ordonnance or 0 for d in o.dossiers.all()), 0)


class RecurrenteSerializer(serializers.ModelSerializer):
    direction_nom = serializers.CharField(source="direction.nom", read_only=True)
    demandeur_nom = serializers.SerializerMethodField()
    fournisseur_nom = serializers.CharField(source="fournisseur.raison_sociale", read_only=True, default=None)
    ligne_code = serializers.CharField(source="ligne.code", read_only=True, default=None)

    class Meta:
        model = DepenseRecurrente
        fields = ["id", "libelle", "type_depense", "direction", "direction_nom", "demandeur", "demandeur_nom", "ligne", "ligne_code", "fournisseur",
                  "fournisseur_nom", "montant", "periodicite", "prochaine_echeance", "actif"]
        read_only_fields = ["id", "demandeur"]

    def create(self, validated_data):
        validated_data["demandeur"] = self.context["request"].user
        return super().create(validated_data)

    def get_demandeur_nom(self, o):
        return nom(o.demandeur)

    def validate_montant(self, v):
        if v <= 0:
            raise serializers.ValidationError("Le montant doit être strictement positif.")
        return v
