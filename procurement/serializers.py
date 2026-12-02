from rest_framework import serializers

from referentiels.models import Tiers

from . import services
from .models import (
    Avenant, BesoinAnnuel, Commande, Contrat, EvaluationFournisseur, Garantie, HistoriqueMarche, LignePlan, Livraison, Marche, Offre, Penalite,
    PieceMarche, QualificationFournisseur, Reception,
)


def nom(u):
    return (u.get_full_name() or u.username) if u else None


class BesoinSerializer(serializers.ModelSerializer):
    direction_nom = serializers.CharField(source="direction.nom", read_only=True)
    nature_libelle = serializers.CharField(source="get_nature_display", read_only=True)
    statut_libelle = serializers.CharField(source="get_statut_display", read_only=True)
    cree_par_nom = serializers.SerializerMethodField()

    class Meta:
        model = BesoinAnnuel
        fields = ["id", "exercice", "direction", "direction_nom", "objet", "nature", "nature_libelle", "description", "quantite", "montant_estime", "justification",
                  "periode_souhaitee", "statut", "statut_libelle", "motif_decision", "cree_par_nom", "cree_le"]
        read_only_fields = ["id", "statut", "motif_decision", "cree_le"]
        extra_kwargs = {"exercice": {"required": False}, "direction": {"required": False}}

    def get_cree_par_nom(self, o):
        return nom(o.cree_par)


class LignePlanSerializer(serializers.ModelSerializer):
    direction_nom = serializers.CharField(source="direction.nom", read_only=True)
    nature_libelle = serializers.CharField(source="get_nature_display", read_only=True)
    procedure_libelle = serializers.CharField(source="get_procedure_display", read_only=True)
    statut_libelle = serializers.CharField(source="get_statut_display", read_only=True)
    ligne_code = serializers.CharField(source="ligne_budgetaire.code", read_only=True, default=None)
    procedure_suggeree = serializers.SerializerMethodField()
    marche = serializers.SerializerMethodField()

    class Meta:
        model = LignePlan
        fields = ["id", "exercice", "besoin", "direction", "direction_nom", "objet", "nature", "nature_libelle", "procedure", "procedure_libelle", "procedure_suggeree",
                  "montant_estime", "ligne_budgetaire", "ligne_code", "date_lancement_prevue", "date_attribution_prevue", "date_fin_prevue", "statut", "statut_libelle", "marche"]
        read_only_fields = ["id", "besoin", "statut"]

    def get_procedure_suggeree(self, o):
        return services.procedure_suggeree(o.montant_estime)

    def get_marche(self, o):
        m = o.marches.exclude(statut__in=("ANNULE", "INFRUCTUEUX")).first()
        return {"id": m.pk, "numero": m.numero} if m else None


class OffreSerializer(serializers.ModelSerializer):
    soumissionnaire_nom = serializers.CharField(source="soumissionnaire.raison_sociale", read_only=True)

    class Meta:
        model = Offre
        fields = ["id", "soumissionnaire", "soumissionnaire_nom", "montant", "delai_jours", "date_reception", "recevable", "motif_rejet", "note_technique",
                  "note_financiere", "note_globale", "rang", "observation"]


class AvenantSerializer(serializers.ModelSerializer):
    statut_libelle = serializers.CharField(source="get_statut_display", read_only=True)
    propose_par_nom = serializers.SerializerMethodField()

    class Meta:
        model = Avenant
        fields = ["id", "numero", "objet", "variation_montant", "variation_delai_jours", "date_avenant", "statut", "statut_libelle", "propose_par_nom", "decide_le", "motif_decision"]

    def get_propose_par_nom(self, o):
        return nom(o.propose_par)


class GarantieSerializer(serializers.ModelSerializer):
    type_libelle = serializers.CharField(source="get_type_garantie_display", read_only=True)
    statut_libelle = serializers.CharField(source="get_statut_display", read_only=True)
    contrat_numero = serializers.CharField(source="contrat.numero", read_only=True)
    fournisseur_nom = serializers.CharField(source="contrat.fournisseur.raison_sociale", read_only=True)
    echue = serializers.SerializerMethodField()

    class Meta:
        model = Garantie
        fields = ["id", "contrat", "contrat_numero", "fournisseur_nom", "type_garantie", "type_libelle", "montant", "emetteur", "reference", "date_emission", "date_echeance",
                  "statut", "statut_libelle", "liberee_le", "echue"]
        read_only_fields = ["id", "statut", "liberee_le"]

    def get_echue(self, o):
        from django.utils import timezone

        return bool(o.statut == "ACTIVE" and o.date_echeance and o.date_echeance < timezone.localdate())


class LivraisonSerializer(serializers.ModelSerializer):
    class Meta:
        model = Livraison
        fields = ["id", "date_livraison", "bon_livraison", "montant", "conforme", "observation"]


class CommandeSerializer(serializers.ModelSerializer):
    statut_libelle = serializers.CharField(source="get_statut_display", read_only=True)
    livraisons = LivraisonSerializer(many=True, read_only=True)
    livre = serializers.SerializerMethodField()

    class Meta:
        model = Commande
        fields = ["id", "reference", "objet", "montant", "date_commande", "date_livraison_prevue", "statut", "statut_libelle", "livre", "livraisons"]

    def get_livre(self, o):
        return sum((l.montant for l in o.livraisons.all() if l.conforme), 0)


class ReceptionSerializer(serializers.ModelSerializer):
    type_libelle = serializers.CharField(source="get_type_reception_display", read_only=True)

    class Meta:
        model = Reception
        fields = ["id", "type_reception", "type_libelle", "date_reception", "reserves", "conforme", "pv_numero"]


class PenaliteSerializer(serializers.ModelSerializer):
    statut_libelle = serializers.CharField(source="get_statut_display", read_only=True)

    class Meta:
        model = Penalite
        fields = ["id", "motif", "jours_retard", "montant", "date_penalite", "statut", "statut_libelle"]


class PieceSerializer(serializers.ModelSerializer):
    type_libelle = serializers.CharField(source="get_type_piece_display", read_only=True)
    ajoute_par_nom = serializers.SerializerMethodField()

    class Meta:
        model = PieceMarche
        fields = ["id", "type_piece", "type_libelle", "libelle", "fichier", "ajoute_par_nom", "ajoute_le"]
        read_only_fields = ["id", "ajoute_le"]

    def get_ajoute_par_nom(self, o):
        return nom(o.ajoute_par)


class HistoriqueSerializer(serializers.ModelSerializer):
    par_nom = serializers.SerializerMethodField()

    class Meta:
        model = HistoriqueMarche
        fields = ["id", "etape", "detail", "par_nom", "date"]

    def get_par_nom(self, o):
        return nom(o.par)


class ContratSerializer(serializers.ModelSerializer):
    fournisseur_nom = serializers.CharField(source="fournisseur.raison_sociale", read_only=True)
    statut_libelle = serializers.CharField(source="get_statut_display", read_only=True)
    montant_actuel = serializers.SerializerMethodField()
    date_fin_prevue = serializers.SerializerMethodField()
    avenants = AvenantSerializer(many=True, read_only=True)
    garanties = GarantieSerializer(many=True, read_only=True)
    commandes = CommandeSerializer(many=True, read_only=True)
    receptions = ReceptionSerializer(many=True, read_only=True)
    penalites = PenaliteSerializer(many=True, read_only=True)

    class Meta:
        model = Contrat
        fields = ["id", "numero", "fournisseur", "fournisseur_nom", "objet", "montant_initial", "montant_actuel", "date_signature", "date_demarrage", "date_fin_prevue",
                  "delai_execution_jours", "taux_penalite_jour", "plafond_penalite_pct", "taux_retenue_garantie", "statut", "statut_libelle", "avenants", "garanties",
                  "commandes", "receptions", "penalites"]

    def get_montant_actuel(self, o):
        return services.montant_actuel(o)

    def get_date_fin_prevue(self, o):
        return services.date_fin_contractuelle(o)


class MarcheSerializer(serializers.ModelSerializer):
    direction_nom = serializers.CharField(source="direction.nom", read_only=True)
    nature_libelle = serializers.CharField(source="get_nature_display", read_only=True)
    procedure_libelle = serializers.CharField(source="get_procedure_display", read_only=True)
    statut_libelle = serializers.CharField(source="get_statut_display", read_only=True)
    attributaire_nom = serializers.CharField(source="attributaire.raison_sociale", read_only=True, default=None)
    ligne_code = serializers.CharField(source="ligne_budgetaire.code", read_only=True, default=None)
    nb_offres = serializers.IntegerField(source="offres.count", read_only=True)
    actions = serializers.SerializerMethodField()

    class Meta:
        model = Marche
        fields = ["id", "numero", "exercice", "ligne_plan", "direction", "direction_nom", "objet", "description", "nature", "nature_libelle", "procedure", "procedure_libelle",
                  "montant_estime", "ligne_budgetaire", "ligne_code", "statut", "statut_libelle", "reference_appel", "date_lancement", "date_limite_offres", "date_ouverture_plis",
                  "attributaire", "attributaire_nom", "montant_attribue", "date_attribution", "motif_cloture", "nb_offres", "actions", "cree_le"]
        read_only_fields = ["id", "numero", "statut", "attributaire", "montant_attribue", "date_attribution", "date_ouverture_plis", "motif_cloture", "cree_le"]
        extra_kwargs = {"exercice": {"required": False}, "direction": {"required": False}, "ligne_plan": {"required": False}}

    def get_actions(self, o):
        r = self.context.get("request")
        return services.actions_possibles(r.user, o) if r else []


class MarcheDetailSerializer(MarcheSerializer):
    offres = OffreSerializer(many=True, read_only=True)
    contrat = serializers.SerializerMethodField()
    pieces = PieceSerializer(many=True, read_only=True)
    historique = HistoriqueSerializer(many=True, read_only=True)
    execution = serializers.SerializerMethodField()
    depenses = serializers.SerializerMethodField()

    class Meta(MarcheSerializer.Meta):
        fields = MarcheSerializer.Meta.fields + ["offres", "contrat", "pieces", "historique", "execution", "depenses"]

    def get_contrat(self, o):
        c = getattr(o, "contrat", None)
        return ContratSerializer(c, context=self.context).data if c else None

    def get_execution(self, o):
        return services.execution(o)

    def get_depenses(self, o):
        return [{"id": d.pk, "numero": d.numero, "objet": d.objet, "statut": d.get_statut_display(), "montant_estime": d.montant_estime, "montant_paye": d.montant_paye}
                for d in o.dossiers_depense.all()]


class QualificationSerializer(serializers.ModelSerializer):
    statut_libelle = serializers.CharField(source="get_statut_display", read_only=True)

    class Meta:
        model = QualificationFournisseur
        fields = ["statut", "statut_libelle", "categories", "date_agrement", "regularite_fiscale_jusqu", "regularite_sociale_jusqu", "registre_commerce_jusqu", "motif"]


class EvaluationSerializer(serializers.ModelSerializer):
    evalue_par_nom = serializers.SerializerMethodField()
    marche_numero = serializers.CharField(source="marche.numero", read_only=True, default=None)

    class Meta:
        model = EvaluationFournisseur
        fields = ["id", "marche", "marche_numero", "note", "delais", "qualite", "commentaire", "date", "evalue_par_nom"]

    def get_evalue_par_nom(self, o):
        return nom(o.evalue_par)


class FournisseurSerializer(serializers.ModelSerializer):
    qualification = serializers.SerializerMethodField()
    fiche = serializers.SerializerMethodField()

    class Meta:
        model = Tiers
        fields = ["id", "code", "type_tiers", "raison_sociale", "sigle", "ncc", "rccm", "adresse", "ville", "telephone", "email", "contact_nom", "banque", "rib", "actif", "bloque",
                  "motif_blocage", "qualification", "fiche"]

    def get_qualification(self, o):
        q = getattr(o, "qualification", None)
        return QualificationSerializer(q).data if q else {"statut": "EN_ATTENTE", "statut_libelle": "Non qualifié"}

    def get_fiche(self, o):
        return services.fiche_fournisseur(o)
