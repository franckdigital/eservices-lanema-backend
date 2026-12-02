from rest_framework import serializers

from comptabilite_caisse.models import Caisse, MouvementCaisse
from comptabilite_tresorerie.models import CompteBancaire, MouvementBancaire

from . import services
from .models import ArreteCaisse, LigneReleve, PrevisionManuelle, Rapprochement, ReleveBancaire, VirementInterne


def nom(u):
    return (u.get_full_name() or u.username) if u else None


class CompteSerializer(serializers.ModelSerializer):
    solde = serializers.SerializerMethodField()
    type_libelle = serializers.CharField(source="get_type_compte_display", read_only=True)
    compte_comptable_numero = serializers.CharField(source="compte_comptable.numero", read_only=True, default=None)
    non_rapproches = serializers.SerializerMethodField()

    class Meta:
        model = CompteBancaire
        fields = ["id", "nom_banque", "numero_compte", "intitule", "type_compte", "type_libelle", "devise", "solde_initial", "solde", "seuil_alerte", "date_ouverture",
                  "compte_comptable", "compte_comptable_numero", "observations", "actif", "non_rapproches"]
        read_only_fields = ["id"]

    def get_solde(self, o):
        return services.solde_compte(o)

    def get_non_rapproches(self, o):
        return o.mouvements.filter(rapproche=False).count()

    def validate_solde_initial(self, v):
        if self.instance and self.instance.mouvements.exists() and v != self.instance.solde_initial:
            raise serializers.ValidationError("Le solde initial ne peut plus être modifié : des mouvements existent.")
        return v


class CaisseSerializer(serializers.ModelSerializer):
    solde = serializers.SerializerMethodField()
    responsable_nom = serializers.SerializerMethodField()
    compte_comptable_numero = serializers.CharField(source="compte_comptable.numero", read_only=True, default=None)

    class Meta:
        model = Caisse
        fields = ["id", "nom", "responsable", "responsable_nom", "solde_initial", "solde", "plafond", "seuil_alerte", "compte_comptable", "compte_comptable_numero", "actif"]
        read_only_fields = ["id"]

    def get_solde(self, o):
        return services.solde_caisse(o)

    def get_responsable_nom(self, o):
        return nom(o.responsable)

    def validate_solde_initial(self, v):
        if self.instance and self.instance.mouvements.exists() and v != self.instance.solde_initial:
            raise serializers.ValidationError("Le solde initial ne peut plus être modifié : des mouvements existent.")
        return v


class MouvementSerializer(serializers.ModelSerializer):
    compte_libelle = serializers.SerializerMethodField()
    saisi_par_nom = serializers.SerializerMethodField()
    liaison = serializers.SerializerMethodField()

    class Meta:
        model = MouvementBancaire
        fields = ["id", "compte", "compte_libelle", "type_mouvement", "montant", "date_mouvement", "libelle", "reference", "source", "rapproche", "saisi_par_nom", "liaison", "created_at"]
        read_only_fields = ["id", "source", "rapproche", "created_at"]

    def get_compte_libelle(self, o):
        return f"{o.compte.nom_banque} - {o.compte.numero_compte}"

    def get_saisi_par_nom(self, o):
        return nom(o.saisi_par)

    def get_liaison(self, o):
        l = getattr(o, "liaison", None)
        return {"type": l.flux_type, "id": l.flux_id} if l else None


class MouvementCaisseSerializer(serializers.ModelSerializer):
    caisse_nom = serializers.CharField(source="caisse.nom", read_only=True)
    saisi_par_nom = serializers.SerializerMethodField()

    class Meta:
        model = MouvementCaisse
        fields = ["id", "caisse", "caisse_nom", "type_mouvement", "montant", "date_mouvement", "motif", "reference", "saisi_par_nom"]
        read_only_fields = ["id", "date_mouvement"]

    def get_saisi_par_nom(self, o):
        return nom(o.saisi_par)


class ArreteSerializer(serializers.ModelSerializer):
    caisse_nom = serializers.CharField(source="caisse.nom", read_only=True)
    arrete_par_nom = serializers.SerializerMethodField()

    class Meta:
        model = ArreteCaisse
        fields = ["id", "caisse", "caisse_nom", "date_arrete", "solde_theorique", "solde_compte", "ecart", "observation", "arrete_par_nom", "created_at"]
        read_only_fields = ["id", "solde_theorique", "ecart", "created_at"]

    def get_arrete_par_nom(self, o):
        return nom(o.arrete_par)


class VirementInterneSerializer(serializers.ModelSerializer):
    source_libelle = serializers.SerializerMethodField()
    cible_libelle = serializers.SerializerMethodField()
    cree_par_nom = serializers.SerializerMethodField()

    class Meta:
        model = VirementInterne
        fields = ["id", "montant", "date_virement", "motif", "compte_source", "caisse_source", "compte_cible", "caisse_cible", "source_libelle", "cible_libelle", "cree_par_nom", "created_at"]
        read_only_fields = ["id", "created_at"]

    def get_source_libelle(self, o):
        return o.caisse_source.nom if o.caisse_source else f"{o.compte_source.nom_banque} - {o.compte_source.numero_compte}"

    def get_cible_libelle(self, o):
        return o.caisse_cible.nom if o.caisse_cible else f"{o.compte_cible.nom_banque} - {o.compte_cible.numero_compte}"

    def get_cree_par_nom(self, o):
        return nom(o.cree_par)


class LigneReleveSerializer(serializers.ModelSerializer):
    statut_libelle = serializers.CharField(source="get_statut_display", read_only=True)
    montant = serializers.DecimalField(max_digits=16, decimal_places=2, read_only=True)
    sens = serializers.CharField(read_only=True)
    mouvement_libelle = serializers.CharField(source="mouvement.libelle", read_only=True, default=None)

    class Meta:
        model = LigneReleve
        fields = ["id", "date_operation", "libelle", "reference", "credit", "debit", "montant", "sens", "statut", "statut_libelle", "mouvement", "mouvement_libelle", "commentaire"]


class ReleveSerializer(serializers.ModelSerializer):
    compte_libelle = serializers.SerializerMethodField()
    importe_par_nom = serializers.SerializerMethodField()
    nb_lignes = serializers.SerializerMethodField()
    statut = serializers.SerializerMethodField()
    a_traiter = serializers.SerializerMethodField()

    class Meta:
        model = ReleveBancaire
        fields = ["id", "compte", "compte_libelle", "nom_fichier", "date_debut", "date_fin", "solde_initial", "solde_final", "importe_par_nom", "created_at", "nb_lignes", "statut", "a_traiter"]
        read_only_fields = ["id", "nom_fichier", "date_debut", "date_fin", "created_at"]

    def get_compte_libelle(self, o):
        return f"{o.compte.nom_banque} - {o.compte.numero_compte}"

    def get_importe_par_nom(self, o):
        return nom(o.importe_par)

    def get_nb_lignes(self, o):
        return o.lignes.count()

    def get_a_traiter(self, o):
        return o.lignes.filter(statut="A_TRAITER").count()

    def get_statut(self, o):
        r = getattr(o, "rapprochement", None)
        return r.get_statut_display() if r else "Non rapproché"


class MouvementCandidatSerializer(serializers.ModelSerializer):
    class Meta:
        model = MouvementBancaire
        fields = ["id", "type_mouvement", "montant", "date_mouvement", "libelle", "reference"]


class RapprochementSerializer(serializers.ModelSerializer):
    statut_libelle = serializers.CharField(source="get_statut_display", read_only=True)
    valide_par_nom = serializers.SerializerMethodField()

    class Meta:
        model = Rapprochement
        fields = ["id", "date_arrete", "solde_releve", "solde_comptable", "ecart", "ecart_residuel", "statut", "statut_libelle", "commentaire", "valide_par_nom", "valide_le"]

    def get_valide_par_nom(self, o):
        return nom(o.valide_par)


class PrevisionSerializer(serializers.ModelSerializer):
    sens_libelle = serializers.CharField(source="get_sens_display", read_only=True)
    cree_par_nom = serializers.SerializerMethodField()

    class Meta:
        model = PrevisionManuelle
        fields = ["id", "sens", "sens_libelle", "date_prevue", "montant", "libelle", "categorie", "statut", "cree_par_nom", "created_at"]
        read_only_fields = ["id", "created_at"]

    def get_cree_par_nom(self, o):
        return nom(o.cree_par)

    def validate_montant(self, v):
        if v <= 0:
            raise serializers.ValidationError("Le montant doit être strictement positif.")
        return v
