from decimal import Decimal

from rest_framework import serializers

from . import services
from .models import (
    ArticleStock, BonEntree, BonSortie, BonTransfert, CategorieStock, DemandeAppro, InventaireMagasin, LigneBonEntree, LigneBonSortie, LigneBonTransfert,
    LigneDemandeAppro, LigneInventaireMagasin, LotStock, Magasin, MouvementStock, NiveauStock,
)


def nom(u):
    return (u.get_full_name() or u.username) if u else None


class MagasinSerializer(serializers.ModelSerializer):
    type_libelle = serializers.CharField(source="get_type_magasin_display", read_only=True)
    responsable_nom = serializers.SerializerMethodField()
    direction_nom = serializers.CharField(source="direction.nom", read_only=True, default=None)
    nb_agents = serializers.IntegerField(source="agents.count", read_only=True)
    valeur = serializers.SerializerMethodField()

    class Meta:
        model = Magasin
        fields = ["id", "code", "nom", "type_magasin", "type_libelle", "direction", "direction_nom", "responsable", "responsable_nom", "agents", "nb_agents", "adresse", "actif", "valeur"]

    def get_responsable_nom(self, o):
        return nom(o.responsable)

    def get_valeur(self, o):
        from django.db.models import Sum

        return o.niveaux.aggregate(v=Sum("valeur"))["v"] or Decimal("0")


class CategorieSerializer(serializers.ModelSerializer):
    famille_libelle = serializers.CharField(source="get_famille_display", read_only=True)
    compte_numero = serializers.CharField(source="compte_stock.numero", read_only=True, default=None)
    nombre = serializers.IntegerField(source="articles.count", read_only=True)

    class Meta:
        model = CategorieStock
        fields = ["id", "code", "libelle", "famille", "famille_libelle", "compte_stock", "compte_numero", "gere_par_lots", "peremption_obligatoire", "dangereux", "actif", "nombre"]


class ArticleSerializer(serializers.ModelSerializer):
    categorie_libelle = serializers.CharField(source="categorie.libelle", read_only=True)
    famille = serializers.CharField(source="categorie.famille", read_only=True)
    gere_par_lots = serializers.BooleanField(read_only=True)
    dangereux = serializers.BooleanField(source="categorie.dangereux", read_only=True)
    quantite = serializers.SerializerMethodField()
    valeur = serializers.SerializerMethodField()
    cout_moyen = serializers.SerializerMethodField()
    statut_stock = serializers.SerializerMethodField()
    fournisseur_nom = serializers.CharField(source="fournisseur_habituel.raison_sociale", read_only=True, default=None)

    class Meta:
        model = ArticleStock
        fields = ["id", "reference", "designation", "categorie", "categorie_libelle", "famille", "unite", "description", "prix_reference", "seuil_reappro", "quantite_reappro", "stock_minimum",
                  "delai_alerte_peremption", "fournisseur_habituel", "fournisseur_nom", "fiche_securite", "actif", "gere_par_lots", "dangereux", "quantite", "valeur", "cout_moyen", "statut_stock"]
        read_only_fields = ["id", "reference"]

    def _tot(self, o):
        cache = self.context.setdefault("_totaux", services.totaux_articles())
        return cache.get(o.pk, (Decimal("0"), Decimal("0")))

    def get_quantite(self, o):
        return self._tot(o)[0]

    def get_valeur(self, o):
        return self._tot(o)[1]

    def get_cout_moyen(self, o):
        q, v = self._tot(o)
        return services.q2(v / q) if q else Decimal("0")

    def get_statut_stock(self, o):
        q = self._tot(o)[0]
        if o.stock_minimum <= 0 and o.seuil_reappro <= 0:
            return "NORMAL" if q > 0 else "VIDE"
        if q <= 0:
            return "RUPTURE"
        if o.stock_minimum > 0 and q <= o.stock_minimum:
            return "SECURITE"
        if o.seuil_reappro > 0 and q <= o.seuil_reappro:
            return "REAPPRO"
        return "NORMAL"


class NiveauSerializer(serializers.ModelSerializer):
    magasin_nom = serializers.CharField(source="magasin.nom", read_only=True)
    cout_moyen = serializers.SerializerMethodField()

    class Meta:
        model = NiveauStock
        fields = ["id", "magasin", "magasin_nom", "quantite", "valeur", "cout_moyen"]

    def get_cout_moyen(self, o):
        return services.q2(o.cout_moyen)


class LotSerializer(serializers.ModelSerializer):
    article_designation = serializers.CharField(source="article.designation", read_only=True)
    article_reference = serializers.CharField(source="article.reference", read_only=True)
    unite = serializers.CharField(source="article.unite", read_only=True)
    magasin_nom = serializers.CharField(source="magasin.nom", read_only=True)
    statut_libelle = serializers.CharField(source="get_statut_display", read_only=True)
    perime = serializers.SerializerMethodField()
    jours_restants = serializers.SerializerMethodField()

    class Meta:
        model = LotStock
        fields = ["id", "magasin", "magasin_nom", "article", "article_designation", "article_reference", "unite", "numero_lot", "date_reception", "date_peremption", "quantite_initiale", "quantite",
                  "cout_unitaire", "statut", "statut_libelle", "motif_quarantaine", "perime", "jours_restants"]

    def get_perime(self, o):
        from django.utils import timezone

        return bool(o.date_peremption and o.date_peremption < timezone.localdate())

    def get_jours_restants(self, o):
        from django.utils import timezone

        return (o.date_peremption - timezone.localdate()).days if o.date_peremption else None


class MouvementSerializer(serializers.ModelSerializer):
    type_libelle = serializers.CharField(source="get_type_mouvement_display", read_only=True)
    article_designation = serializers.CharField(source="article.designation", read_only=True)
    magasin_nom = serializers.CharField(source="magasin.nom", read_only=True)
    lot_numero = serializers.CharField(source="lot.numero_lot", read_only=True, default=None)
    direction_nom = serializers.CharField(source="direction.nom", read_only=True, default=None)
    par_nom = serializers.SerializerMethodField()

    class Meta:
        model = MouvementStock
        fields = ["id", "date_mouvement", "type_mouvement", "type_libelle", "sens", "magasin_nom", "article", "article_designation", "lot_numero", "quantite", "cout_unitaire", "valeur", "quantite_apres",
                  "valeur_apres", "document_type", "document_numero", "direction_nom", "par_nom"]

    def get_par_nom(self, o):
        return nom(o.par)


class LigneEntreeSerializer(serializers.ModelSerializer):
    article_designation = serializers.CharField(source="article.designation", read_only=True)
    unite = serializers.CharField(source="article.unite", read_only=True)

    class Meta:
        model = LigneBonEntree
        fields = ["id", "article", "article_designation", "unite", "quantite", "cout_unitaire", "numero_lot", "date_peremption"]


class BonEntreeSerializer(serializers.ModelSerializer):
    magasin_nom = serializers.CharField(source="magasin.nom", read_only=True)
    origine_libelle = serializers.CharField(source="get_origine_display", read_only=True)
    statut_libelle = serializers.CharField(source="get_statut_display", read_only=True)
    fournisseur_nom = serializers.CharField(source="fournisseur.raison_sociale", read_only=True, default=None)
    depense_numero = serializers.CharField(source="dossier_depense.numero", read_only=True, default=None)
    marche_numero = serializers.CharField(source="marche.numero", read_only=True, default=None)
    cree_par_nom = serializers.SerializerMethodField()
    valide_par_nom = serializers.SerializerMethodField()
    lignes = LigneEntreeSerializer(many=True, read_only=True)
    montant = serializers.SerializerMethodField()

    class Meta:
        model = BonEntree
        fields = ["id", "numero", "magasin", "magasin_nom", "date_entree", "origine", "origine_libelle", "fournisseur", "fournisseur_nom", "reference_bl", "dossier_depense", "depense_numero", "marche",
                  "marche_numero", "observation", "statut", "statut_libelle", "cree_par_nom", "valide_par_nom", "valide_le", "lignes", "montant"]

    def get_cree_par_nom(self, o):
        return nom(o.cree_par)

    def get_valide_par_nom(self, o):
        return nom(o.valide_par)

    def get_montant(self, o):
        return services.q2(sum((l.quantite * l.cout_unitaire for l in o.lignes.all()), Decimal("0")))


class LigneSortieSerializer(serializers.ModelSerializer):
    article_designation = serializers.CharField(source="article.designation", read_only=True)
    unite = serializers.CharField(source="article.unite", read_only=True)

    class Meta:
        model = LigneBonSortie
        fields = ["id", "article", "article_designation", "unite", "quantite", "valeur"]


class BonSortieSerializer(serializers.ModelSerializer):
    magasin_nom = serializers.CharField(source="magasin.nom", read_only=True)
    motif_libelle = serializers.CharField(source="get_motif_display", read_only=True)
    statut_libelle = serializers.CharField(source="get_statut_display", read_only=True)
    direction_nom = serializers.CharField(source="direction.nom", read_only=True, default=None)
    demande_numero = serializers.CharField(source="demande.numero", read_only=True, default=None)
    cree_par_nom = serializers.SerializerMethodField()
    lignes = LigneSortieSerializer(many=True, read_only=True)

    class Meta:
        model = BonSortie
        fields = ["id", "numero", "magasin", "magasin_nom", "date_sortie", "motif", "motif_libelle", "direction", "direction_nom", "service", "beneficiaire", "demande", "demande_numero", "observation",
                  "statut", "statut_libelle", "cree_par_nom", "valeur_totale", "lignes"]

    def get_cree_par_nom(self, o):
        return nom(o.cree_par)


class LigneTransfertSerializer(serializers.ModelSerializer):
    article_designation = serializers.CharField(source="article.designation", read_only=True)
    unite = serializers.CharField(source="article.unite", read_only=True)

    class Meta:
        model = LigneBonTransfert
        fields = ["id", "article", "article_designation", "unite", "quantite", "valeur", "details_lots"]


class BonTransfertSerializer(serializers.ModelSerializer):
    source_nom = serializers.CharField(source="magasin_source.nom", read_only=True)
    destination_nom = serializers.CharField(source="magasin_destination.nom", read_only=True)
    statut_libelle = serializers.CharField(source="get_statut_display", read_only=True)
    cree_par_nom = serializers.SerializerMethodField()
    lignes = LigneTransfertSerializer(many=True, read_only=True)

    class Meta:
        model = BonTransfert
        fields = ["id", "numero", "magasin_source", "source_nom", "magasin_destination", "destination_nom", "date_transfert", "observation", "statut", "statut_libelle", "cree_par_nom", "lignes"]

    def get_cree_par_nom(self, o):
        return nom(o.cree_par)


class LigneDemandeSerializer(serializers.ModelSerializer):
    article_designation = serializers.CharField(source="article.designation", read_only=True)
    unite = serializers.CharField(source="article.unite", read_only=True)
    disponible = serializers.SerializerMethodField()

    class Meta:
        model = LigneDemandeAppro
        fields = ["id", "article", "article_designation", "unite", "quantite", "quantite_accordee", "disponible"]

    def get_disponible(self, o):
        n = NiveauStock.objects.filter(magasin_id=o.demande.magasin_id, article=o.article).first()
        return n.quantite if n else Decimal("0")


class DemandeSerializer(serializers.ModelSerializer):
    magasin_nom = serializers.CharField(source="magasin.nom", read_only=True)
    direction_nom = serializers.CharField(source="direction.nom", read_only=True)
    type_libelle = serializers.CharField(source="get_type_demande_display", read_only=True)
    statut_libelle = serializers.CharField(source="get_statut_display", read_only=True)
    demandeur_nom = serializers.SerializerMethodField()
    decide_par_nom = serializers.SerializerMethodField()
    depense_numero = serializers.CharField(source="dossier_depense.numero", read_only=True, default=None)
    lignes = LigneDemandeSerializer(many=True, read_only=True)
    actions = serializers.SerializerMethodField()

    class Meta:
        model = DemandeAppro
        fields = ["id", "numero", "type_demande", "type_libelle", "magasin", "magasin_nom", "direction", "direction_nom", "service", "objet", "urgence", "date_souhaitee", "statut", "statut_libelle",
                  "motif_decision", "demandeur_nom", "decide_par_nom", "depense_numero", "lignes", "actions", "cree_le"]

    def get_demandeur_nom(self, o):
        return nom(o.demandeur)

    def get_decide_par_nom(self, o):
        return nom(o.decide_par)

    def get_actions(self, o):
        r = self.context.get("request")
        if not r:
            return []
        u, a = r.user, []
        if o.statut == "BROUILLON" and o.demandeur_id == u.pk:
            a += ["soumettre", "annuler"]
        if o.statut == "SOUMISE" and o.demandeur_id != u.pk and services.gere_magasin(u, o.magasin):
            a += ["valider", "rejeter"]
        if o.statut == "VALIDEE" and services.gere_magasin(u, o.magasin):
            a += ["servir"] if o.type_demande == "INTERNE" else ["transformer"]
        return a


class LigneInventaireSerializer(serializers.ModelSerializer):
    article_designation = serializers.CharField(source="article.designation", read_only=True)
    unite = serializers.CharField(source="article.unite", read_only=True)
    lot_numero = serializers.CharField(source="lot.numero_lot", read_only=True, default=None)
    ecart = serializers.DecimalField(max_digits=14, decimal_places=3, read_only=True)
    valeur_ecart = serializers.SerializerMethodField()

    class Meta:
        model = LigneInventaireMagasin
        fields = ["id", "article", "article_designation", "unite", "lot", "lot_numero", "quantite_theorique", "quantite_comptee", "ecart", "cout_unitaire", "valeur_ecart", "commentaire"]

    def get_valeur_ecart(self, o):
        return services.q2(o.ecart * o.cout_unitaire) if o.ecart is not None else None


class InventaireSerializer(serializers.ModelSerializer):
    magasin_nom = serializers.CharField(source="magasin.nom", read_only=True)
    statut_libelle = serializers.CharField(source="get_statut_display", read_only=True)
    resume = serializers.SerializerMethodField()

    class Meta:
        model = InventaireMagasin
        fields = ["id", "numero", "libelle", "magasin", "magasin_nom", "date_inventaire", "statut", "statut_libelle", "resume"]
        read_only_fields = ["id", "numero", "statut"]

    def get_resume(self, o):
        return services.resume_inventaire(o)
