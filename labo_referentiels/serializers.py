from rest_framework import serializers

from qualite.models import TypeEchantillon

from . import services
from .models import (DomaineAnalyse, EtapeProtocole, FamilleAnalyse, ImportFichier, LimiteApplicable, Matrice, MethodeAnalyse, ModeleFiche, Norme, ParametreAnalytique, ParametreMethode,
                     UniteMesure, VersionMethode, VersionModeleFiche)


def _nom(u):
    return (u.get_full_name() or u.username) if u else None


class DomaineSerializer(serializers.ModelSerializer):
    class Meta:
        model = DomaineAnalyse
        fields = "__all__"


class FamilleSerializer(serializers.ModelSerializer):
    domaine_libelle = serializers.CharField(source="domaine.libelle", read_only=True)
    laboratoire_nom = serializers.CharField(source="laboratoire.nom", read_only=True, default=None)

    class Meta:
        model = FamilleAnalyse
        fields = "__all__"


class UniteSerializer(serializers.ModelSerializer):
    class Meta:
        model = UniteMesure
        fields = "__all__"


class TypeEchantillonSerializer(serializers.ModelSerializer):
    nb_matrices = serializers.IntegerField(source="matrices.count", read_only=True)

    class Meta:
        model = TypeEchantillon
        fields = ("id", "nom", "description", "actif", "nb_matrices")


class MatriceSerializer(serializers.ModelSerializer):
    type_echantillon_nom = serializers.CharField(source="type_echantillon.nom", read_only=True, default=None)

    class Meta:
        model = Matrice
        fields = "__all__"


class ParametreSerializer(serializers.ModelSerializer):
    domaine_libelle = serializers.CharField(source="domaine.libelle", read_only=True)
    famille_libelle = serializers.CharField(source="famille.libelle", read_only=True, default=None)
    unite_symbole = serializers.CharField(source="unite_defaut.symbole", read_only=True, default=None)
    type_libelle = serializers.CharField(source="get_type_resultat_display", read_only=True)

    class Meta:
        model = ParametreAnalytique
        fields = "__all__"


class NormeSerializer(serializers.ModelSerializer):
    statut_libelle = serializers.CharField(source="get_statut_display", read_only=True)
    portee_libelle = serializers.CharField(source="get_portee_display", read_only=True)
    remplacee_par_reference = serializers.CharField(source="remplacee_par.reference", read_only=True, default=None)

    class Meta:
        model = Norme
        fields = "__all__"

    def validate(self, a):
        r = a.get("remplacee_par")
        if r is not None and self.instance is not None and r.pk == self.instance.pk:
            raise serializers.ValidationError({"remplacee_par": "Une norme ne se remplace pas elle-même."})
        if r is not None and a.get("statut", getattr(self.instance, "statut", "EN_VIGUEUR")) == "EN_VIGUEUR":
            a["statut"] = "REMPLACEE"
        return a


class EtapeSerializer(serializers.ModelSerializer):
    class Meta:
        model = EtapeProtocole
        fields = "__all__"


class ParametreMethodeSerializer(serializers.ModelSerializer):
    parametre_libelle = serializers.CharField(source="parametre.libelle", read_only=True)
    parametre_code = serializers.CharField(source="parametre.code", read_only=True)
    unite_symbole = serializers.CharField(source="unite.symbole", read_only=True, default=None)

    class Meta:
        model = ParametreMethode
        fields = "__all__"

    def validate(self, a):
        v = a.get("version") or getattr(self.instance, "version", None)
        if v is not None and v.statut != "BROUILLON":
            raise serializers.ValidationError("La version n'est plus modifiable : créez une nouvelle version.")
        lo, hi = a.get("plage_min"), a.get("plage_max")
        if lo is not None and hi is not None and lo > hi:
            raise serializers.ValidationError({"plage_min": "Le minimum dépasse le maximum."})
        ld, lq = a.get("limite_detection"), a.get("limite_quantification")
        if ld is not None and lq is not None and lq < ld:
            raise serializers.ValidationError({"limite_quantification": "La limite de quantification est supérieure ou égale à la limite de détection."})
        return a


class VersionSerializer(serializers.ModelSerializer):
    statut_libelle = serializers.CharField(source="get_statut_display", read_only=True)
    methode_code = serializers.CharField(source="methode.code", read_only=True)
    methode_intitule = serializers.CharField(source="methode.intitule", read_only=True)
    etapes = EtapeSerializer(many=True, read_only=True)
    parametres = ParametreMethodeSerializer(many=True, read_only=True)
    normes_detail = serializers.SerializerMethodField()
    redigee_par_nom = serializers.SerializerMethodField()
    validee_par_nom = serializers.SerializerMethodField()

    class Meta:
        model = VersionMethode
        fields = "__all__"
        read_only_fields = ["methode", "numero", "statut", "date_fin", "motif_rejet", "redigee_par", "validee_par", "validee_le"]

    def get_normes_detail(self, v):
        return [{"id": n.pk, "reference": n.reference, "statut": n.get_statut_display()} for n in v.normes.all()]

    def get_redigee_par_nom(self, v):
        return _nom(v.redigee_par)

    def get_validee_par_nom(self, v):
        return _nom(v.validee_par)


class MethodeSerializer(serializers.ModelSerializer):
    domaine_libelle = serializers.CharField(source="domaine.libelle", read_only=True)
    laboratoires_noms = serializers.SerializerMethodField()
    versions_resume = serializers.SerializerMethodField()
    en_vigueur = serializers.SerializerMethodField()

    class Meta:
        model = MethodeAnalyse
        fields = ["id", "code", "intitule", "domaine", "domaine_libelle", "familles", "laboratoires", "laboratoires_noms", "accreditee", "actif", "created_at", "versions_resume", "en_vigueur"]
        read_only_fields = ["created_at"]

    def get_laboratoires_noms(self, m):
        return [l.nom for l in m.laboratoires.all()]

    def get_versions_resume(self, m):
        return [{"id": v.pk, "numero": v.numero, "statut": v.statut, "statut_libelle": v.get_statut_display(), "date_effet": v.date_effet, "date_fin": v.date_fin, "motif": v.motif,
                 "nb_parametres": v.parametres.count(), "nb_etapes": v.etapes.count(), "redigee_par": _nom(v.redigee_par), "validee_par": _nom(v.validee_par)} for v in m.versions.all()]

    def get_en_vigueur(self, m):
        v = services.version_en_vigueur(m)
        return {"id": v.pk, "numero": v.numero, "date_effet": v.date_effet} if v else None


class LimiteSerializer(serializers.ModelSerializer):
    parametre_libelle = serializers.CharField(source="parametre.libelle", read_only=True)
    matrice_libelle = serializers.CharField(source="matrice.libelle", read_only=True, default=None)
    norme_reference = serializers.CharField(source="norme.reference", read_only=True, default=None)
    unite_symbole = serializers.CharField(source="unite.symbole", read_only=True, default=None)
    type_libelle = serializers.CharField(source="get_type_limite_display", read_only=True)
    statut_libelle = serializers.CharField(source="get_statut_display", read_only=True)
    saisi_par_nom = serializers.SerializerMethodField()
    validee_par_nom = serializers.SerializerMethodField()

    class Meta:
        model = LimiteApplicable
        fields = "__all__"
        read_only_fields = ["statut", "saisi_par", "validee_par", "validee_le"]

    def get_saisi_par_nom(self, l):
        return _nom(l.saisi_par)

    def get_validee_par_nom(self, l):
        return _nom(l.validee_par)

    def validate(self, a):
        if self.instance is not None and self.instance.statut != "BROUILLON":
            raise serializers.ValidationError("Seule une limite en brouillon est modifiable : abrogez-la et saisissez-en une nouvelle.")
        return a


class VersionModeleSerializer(serializers.ModelSerializer):
    statut_libelle = serializers.CharField(source="get_statut_display", read_only=True)
    depose_par_nom = serializers.SerializerMethodField()
    validee_par_nom = serializers.SerializerMethodField()
    modele_code = serializers.CharField(source="modele.code", read_only=True)

    class Meta:
        model = VersionModeleFiche
        fields = ["id", "modele", "modele_code", "numero", "nom_original", "taille", "hash_sha256", "statut", "statut_libelle", "commentaire", "analyse", "depose_par_nom", "validee_par_nom",
                  "validee_le", "created_at"]

    def get_depose_par_nom(self, v):
        return _nom(v.depose_par)

    def get_validee_par_nom(self, v):
        return _nom(v.validee_par)


class ModeleSerializer(serializers.ModelSerializer):
    type_libelle = serializers.CharField(source="get_type_document_display", read_only=True)
    categorie_libelle = serializers.CharField(source="get_categorie_display", read_only=True)
    methode_code = serializers.CharField(source="methode.code", read_only=True, default=None)
    laboratoire_nom = serializers.CharField(source="laboratoire.nom", read_only=True, default=None)
    versions = VersionModeleSerializer(many=True, read_only=True)

    class Meta:
        model = ModeleFiche
        fields = "__all__"
        read_only_fields = ["cree_par"]


class ImportSerializer(serializers.ModelSerializer):
    statut_libelle = serializers.CharField(source="get_statut_display", read_only=True)
    cree_par_nom = serializers.SerializerMethodField()
    modele_code = serializers.CharField(source="modele_version.modele.code", read_only=True, default=None)

    class Meta:
        model = ImportFichier
        fields = ["id", "nom_original", "type_document", "taille", "analyse", "statut", "statut_libelle", "note", "cree_par_nom", "modele_code", "created_at"]

    def get_cree_par_nom(self, i):
        return _nom(i.cree_par)
