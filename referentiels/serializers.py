from rest_framework import serializers

from comptabilite_ecritures.models import CompteComptable, JournalComptable

from .models import Devise, ExerciceBudgetaire, Parametre, TauxChange, Tiers


class ExerciceSerializer(serializers.ModelSerializer):
    statut_libelle = serializers.CharField(source="get_statut_display", read_only=True)

    class Meta:
        model = ExerciceBudgetaire
        fields = ["id", "code", "libelle", "date_debut", "date_fin", "statut", "statut_libelle", "est_courant", "date_cloture", "created_at"]
        read_only_fields = ["id", "statut", "statut_libelle", "date_cloture", "created_at"]

    def validate(self, attrs):
        debut = attrs.get("date_debut", getattr(self.instance, "date_debut", None))
        fin = attrs.get("date_fin", getattr(self.instance, "date_fin", None))
        if debut and fin and fin < debut:
            raise serializers.ValidationError("La date de fin précède la date de début.")
        if debut and fin:
            chevauche = ExerciceBudgetaire.objects.filter(date_debut__lte=fin, date_fin__gte=debut)
            if self.instance:
                chevauche = chevauche.exclude(pk=self.instance.pk)
            if chevauche.exists():
                raise serializers.ValidationError("Cette période chevauche un autre exercice.")
        if self.instance and self.instance.statut == "VERROUILLE":
            raise serializers.ValidationError("Un exercice verrouillé ne peut plus être modifié.")
        return attrs


class DeviseSerializer(serializers.ModelSerializer):
    dernier_taux = serializers.SerializerMethodField()

    class Meta:
        model = Devise
        fields = ["id", "code", "libelle", "symbole", "decimales", "est_devise_base", "actif", "dernier_taux"]

    def get_dernier_taux(self, obj):
        t = obj.taux.first()
        return str(t.taux) if t else None


class TauxChangeSerializer(serializers.ModelSerializer):
    devise_code = serializers.CharField(source="devise.code", read_only=True)

    class Meta:
        model = TauxChange
        fields = ["id", "devise", "devise_code", "date_effet", "taux"]


class TiersSerializer(serializers.ModelSerializer):
    type_libelle = serializers.CharField(source="get_type_tiers_display", read_only=True)
    compte_collectif_numero = serializers.CharField(source="compte_collectif.numero", read_only=True, default=None)

    class Meta:
        model = Tiers
        fields = [
            "id", "code", "type_tiers", "type_libelle", "raison_sociale", "sigle", "ncc", "rccm", "adresse", "ville", "pays",
            "telephone", "email", "contact_nom", "banque", "rib", "compte_collectif", "compte_collectif_numero",
            "devise_defaut", "actif", "bloque", "motif_blocage", "created_at", "updated_at",
        ]
        read_only_fields = ["id", "code", "created_at", "updated_at"]


class ParametreSerializer(serializers.ModelSerializer):
    class Meta:
        model = Parametre
        fields = ["id", "cle", "valeur", "type_valeur", "groupe", "description", "modifie_le"]
        read_only_fields = ["id", "modifie_le"]

    def validate(self, attrs):
        tmp = Parametre(**{**{"valeur": "", "type_valeur": "TEXT"}, **attrs}) if not self.instance else self.instance
        if self.instance:
            for k, v in attrs.items():
                setattr(tmp, k, v)
        if tmp.type_valeur != "TEXT" and tmp.valeur != "" and tmp.valeur_typee() is None:
            raise serializers.ValidationError({"valeur": "Valeur incompatible avec le type choisi."})
        return attrs


class CompteSerializer(serializers.ModelSerializer):
    classe = serializers.SerializerMethodField()

    class Meta:
        model = CompteComptable
        fields = ["id", "numero", "intitule", "type_compte", "classe"]

    def get_classe(self, obj):
        return obj.numero[:1]


class JournalComptableSerializer(serializers.ModelSerializer):
    class Meta:
        model = JournalComptable
        fields = ["id", "code", "libelle"]
