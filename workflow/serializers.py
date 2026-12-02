from django.contrib.auth.models import User
from django.db import transaction
from rest_framework import serializers

from . import engine
from .models import ActionValidation, CircuitValidation, Delegation, EtapeCircuit, InstanceValidation, JournalOperation


def nom_utilisateur(u):
    return (u.get_full_name() or u.username) if u else None


class EtapeSerializer(serializers.ModelSerializer):
    approbateur_libelle = serializers.CharField(source="get_approbateur_display", read_only=True)

    class Meta:
        model = EtapeCircuit
        fields = ["id", "ordre", "libelle", "approbateur", "approbateur_libelle", "fonction", "montant_min", "montant_max", "delegable", "delai_jours"]

    def validate(self, attrs):
        mn, mx = attrs.get("montant_min", 0), attrs.get("montant_max")
        if mx is not None and mx < mn:
            raise serializers.ValidationError("Le montant maximum est inférieur au minimum.")
        return attrs


class CircuitSerializer(serializers.ModelSerializer):
    etapes = EtapeSerializer(many=True, required=False)

    class Meta:
        model = CircuitValidation
        fields = ["id", "code", "libelle", "description", "actif", "etapes"]

    @transaction.atomic
    def create(self, validated):
        etapes = validated.pop("etapes", [])
        c = CircuitValidation.objects.create(**validated)
        for e in etapes:
            EtapeCircuit.objects.create(circuit=c, **e)
        return c

    @transaction.atomic
    def update(self, instance, validated):
        etapes = validated.pop("etapes", None)
        for k, v in validated.items():
            setattr(instance, k, v)
        instance.save()
        if etapes is not None:
            # Les étapes déjà utilisées par des actions sont protégées (PROTECT) :
            # on met à jour par position et on ne supprime que les étapes sans action.
            existantes = list(instance.etapes.all())
            for i, e in enumerate(etapes):
                if i < len(existantes):
                    for k, v in e.items():
                        setattr(existantes[i], k, v)
                    existantes[i].save()
                else:
                    EtapeCircuit.objects.create(circuit=instance, **e)
            for extra in existantes[len(etapes):]:
                if ActionValidation.objects.filter(etape=extra).exists():
                    raise serializers.ValidationError("Une étape déjà utilisée dans une validation ne peut pas être supprimée.")
                extra.delete()
        return instance


class DelegationSerializer(serializers.ModelSerializer):
    delegant_nom = serializers.SerializerMethodField()
    delegataire_nom = serializers.SerializerMethodField()
    circuit_code = serializers.CharField(source="circuit.code", read_only=True, default=None)
    active = serializers.SerializerMethodField()

    class Meta:
        model = Delegation
        fields = ["id", "delegant", "delegant_nom", "delegataire", "delegataire_nom", "circuit", "circuit_code",
                  "date_debut", "date_fin", "motif", "revoquee", "active", "created_at"]
        read_only_fields = ["id", "revoquee", "created_at", "delegant"]

    def get_delegant_nom(self, o):
        return nom_utilisateur(o.delegant)

    def get_delegataire_nom(self, o):
        return nom_utilisateur(o.delegataire)

    def get_active(self, o):
        from django.utils import timezone
        return o.est_active(timezone.localdate())

    def validate(self, attrs):
        request = self.context["request"]
        delegant = self.initial_data.get("delegant")
        from referentiels.permissions import est_admin_daaf

        if delegant and est_admin_daaf(request.user):
            try:
                delegant_user = User.objects.get(pk=delegant)
            except (User.DoesNotExist, ValueError):
                raise serializers.ValidationError({"delegant": "Utilisateur introuvable."})
        else:
            delegant_user = request.user
        attrs["delegant"] = delegant_user
        if attrs["delegataire"].pk == delegant_user.pk:
            raise serializers.ValidationError({"delegataire": "On ne peut pas se déléguer à soi-même."})
        if attrs["date_fin"] < attrs["date_debut"]:
            raise serializers.ValidationError({"date_fin": "La fin précède le début."})
        if not any(engine.est_qualifie(delegant_user, a, None) for a in ("DAAF", "RESP_FINANCIER", "AGENT_COMPTABLE", "DG")):
            raise serializers.ValidationError("Seul un titulaire d'une fonction de validation (DAAF, responsable financier, Agent comptable, DG) peut déléguer.")
        return attrs


class ActionSerializer(serializers.ModelSerializer):
    acteur_nom = serializers.SerializerMethodField()
    au_titre_de_nom = serializers.SerializerMethodField()
    etape_libelle = serializers.CharField(source="etape.libelle", read_only=True)

    class Meta:
        model = ActionValidation
        fields = ["id", "etape", "etape_libelle", "acteur", "acteur_nom", "au_titre_de", "au_titre_de_nom", "decision", "commentaire", "created_at"]

    def get_acteur_nom(self, o):
        return nom_utilisateur(o.acteur)

    def get_au_titre_de_nom(self, o):
        return nom_utilisateur(o.au_titre_de)


class InstanceSerializer(serializers.ModelSerializer):
    circuit_code = serializers.CharField(source="circuit.code", read_only=True)
    circuit_libelle = serializers.CharField(source="circuit.libelle", read_only=True)
    demandeur_nom = serializers.SerializerMethodField()
    statut_libelle = serializers.CharField(source="get_statut_display", read_only=True)
    etape_courante = serializers.SerializerMethodField()
    peut_decider = serializers.SerializerMethodField()
    actions = ActionSerializer(many=True, read_only=True)

    class Meta:
        model = InstanceValidation
        fields = ["id", "circuit", "circuit_code", "circuit_libelle", "objet_type", "objet_id", "objet_ref", "libelle", "montant",
                  "devise", "demandeur", "demandeur_nom", "statut", "statut_libelle", "etape_courante", "peut_decider", "actions",
                  "created_at", "termine_le"]
        read_only_fields = ["id", "demandeur", "statut", "created_at", "termine_le"]

    def get_demandeur_nom(self, o):
        return nom_utilisateur(o.demandeur)

    def get_etape_courante(self, o):
        e = engine.etape_courante(o) if o.statut == "EN_COURS" else None
        return {"id": e.id, "libelle": e.libelle, "approbateur": e.get_approbateur_display()} if e else None

    def get_peut_decider(self, o):
        request = self.context.get("request")
        return bool(request and engine.peut_decider(request.user, o)[0])


class JournalSerializer(serializers.ModelSerializer):
    action_libelle = serializers.CharField(source="get_action_display", read_only=True)

    class Meta:
        model = JournalOperation
        fields = ["id", "acteur", "acteur_nom", "action", "action_libelle", "modele", "objet_id", "objet_repr", "changements", "ip", "created_at"]
