from rest_framework import serializers

from .models import AnnexeCompteFinancier, CompteFinancier, Ecriture, LigneEcriture, ParametrageComptable, PeriodeComptable, PoursuiteRecouvrement, TransmissionCompteFinancier


def nom(u):
    return (u.get_full_name() or u.username) if u else None


class PeriodeSerializer(serializers.ModelSerializer):
    statut_libelle = serializers.CharField(source="get_statut_display", read_only=True)
    nb_ecritures = serializers.SerializerMethodField()
    nb_brouillons = serializers.SerializerMethodField()
    cloturee_par_nom = serializers.SerializerMethodField()

    class Meta:
        model = PeriodeComptable
        fields = ["id", "exercice", "code", "date_debut", "date_fin", "statut", "statut_libelle", "nb_ecritures", "nb_brouillons", "cloturee_par_nom", "cloturee_le"]

    def get_nb_ecritures(self, o):
        return o.ecritures.count()

    def get_nb_brouillons(self, o):
        return o.ecritures.filter(statut="BROUILLON").count()

    def get_cloturee_par_nom(self, o):
        return nom(o.cloturee_par)


class ParametrageSerializer(serializers.ModelSerializer):
    compte_numero = serializers.CharField(source="compte.numero", read_only=True)
    compte_intitule = serializers.CharField(source="compte.intitule", read_only=True)

    class Meta:
        model = ParametrageComptable
        fields = ["id", "cle", "libelle", "compte", "compte_numero", "compte_intitule"]
        read_only_fields = ["id", "cle", "libelle"]


class LigneSerializer(serializers.ModelSerializer):
    compte_numero = serializers.CharField(source="compte.numero", read_only=True)
    compte_intitule = serializers.CharField(source="compte.intitule", read_only=True)
    tiers_nom = serializers.CharField(source="tiers.raison_sociale", read_only=True, default=None)

    class Meta:
        model = LigneEcriture
        fields = ["id", "compte", "compte_numero", "compte_intitule", "tiers", "tiers_nom", "libelle", "debit", "credit", "lettrage"]


class EcritureSerializer(serializers.ModelSerializer):
    journal_code = serializers.CharField(source="journal.code", read_only=True)
    periode_code = serializers.CharField(source="periode.code", read_only=True)
    statut_libelle = serializers.CharField(source="get_statut_display", read_only=True)
    origine_libelle = serializers.CharField(source="get_origine_display", read_only=True)
    total_debit = serializers.DecimalField(max_digits=16, decimal_places=2, read_only=True)
    total_credit = serializers.DecimalField(max_digits=16, decimal_places=2, read_only=True)
    cree_par_nom = serializers.SerializerMethodField()
    valide_par_nom = serializers.SerializerMethodField()
    extournee = serializers.SerializerMethodField()

    class Meta:
        model = Ecriture
        fields = ["id", "numero", "journal", "journal_code", "periode", "periode_code", "date_ecriture", "libelle", "reference_piece", "statut", "statut_libelle", "origine",
                  "origine_libelle", "source_type", "source_id", "total_debit", "total_credit", "cree_par_nom", "valide_par_nom", "valide_le", "extourne_de", "extournee", "created_at"]
        read_only_fields = ["id", "numero", "periode", "statut", "origine", "source_type", "source_id", "valide_le", "extourne_de", "created_at"]

    def get_cree_par_nom(self, o):
        return nom(o.cree_par)

    def get_valide_par_nom(self, o):
        return nom(o.valide_par)

    def get_extournee(self, o):
        return o.extournes.exists()


class EcritureDetailSerializer(EcritureSerializer):
    lignes = LigneSerializer(many=True, read_only=True)

    class Meta(EcritureSerializer.Meta):
        fields = EcritureSerializer.Meta.fields + ["lignes"]


class PoursuiteSerializer(serializers.ModelSerializer):
    etape_libelle = serializers.CharField(source="get_etape_display", read_only=True)
    par_nom = serializers.SerializerMethodField()
    titre_numero = serializers.CharField(source="titre.numero", read_only=True)
    tiers_nom = serializers.CharField(source="titre.tiers.raison_sociale", read_only=True)
    reste = serializers.DecimalField(source="titre.reste_a_encaisser", max_digits=16, decimal_places=2, read_only=True)

    class Meta:
        model = PoursuiteRecouvrement
        fields = ["id", "titre", "titre_numero", "tiers_nom", "reste", "etape", "etape_libelle", "date_etape", "observation", "par_nom", "created_at"]
        read_only_fields = ["id", "created_at"]

    def get_par_nom(self, o):
        return nom(o.par)


class AnnexeSerializer(serializers.ModelSerializer):
    statut_libelle = serializers.CharField(source="get_statut_display", read_only=True)
    fichier_url = serializers.SerializerMethodField()
    maj_par_nom = serializers.SerializerMethodField()

    class Meta:
        model = AnnexeCompteFinancier
        fields = ["id", "rubrique", "statut", "statut_libelle", "commentaire", "fichier_url", "maj_par_nom", "maj_le"]

    def get_fichier_url(self, o):
        r = self.context.get("request")
        return r.build_absolute_uri(o.fichier.url) if r and o.fichier else None

    def get_maj_par_nom(self, o):
        return nom(o.maj_par)


class TransmissionCFSerializer(serializers.ModelSerializer):
    transmis_par_nom = serializers.SerializerMethodField()

    class Meta:
        model = TransmissionCompteFinancier
        fields = ["id", "destinataire", "reference", "date_transmission", "observation", "transmis_par_nom"]

    def get_transmis_par_nom(self, o):
        return nom(o.transmis_par)


class CompteFinancierSerializer(serializers.ModelSerializer):
    exercice_code = serializers.CharField(source="exercice.code", read_only=True)
    statut_libelle = serializers.CharField(source="get_statut_display", read_only=True)
    annexes = AnnexeSerializer(many=True, read_only=True)
    transmissions = TransmissionCFSerializer(many=True, read_only=True)
    arrete_par_nom = serializers.SerializerMethodField()

    class Meta:
        model = CompteFinancier
        fields = ["id", "exercice", "exercice_code", "statut", "statut_libelle", "arrete_par_nom", "arrete_le", "observation", "annexes", "transmissions"]

    def get_arrete_par_nom(self, o):
        return nom(o.arrete_par)
