from django.contrib.auth.models import User
from django.db.models import Q
from rest_framework import permissions, serializers, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView

from workflow.audit import AuditMixin, journaliser
from workflow.models import CircuitValidation, EtapeCircuit, JournalOperation

from . import services
from .models import FONCTIONS, MODULES, NIVEAUX, TYPES_REFERENTIEL, AffectationFonction, DroitModule, Referentiel


def droit(module, lecture=1, ecriture=2):
    """Permission DRF fondée sur la matrice des droits DFIR."""

    class _Droit(permissions.BasePermission):
        def has_permission(self, request, view):
            u = request.user
            if not (u and u.is_authenticated):
                return False
            return services.peut(u, module, lecture if request.method in permissions.SAFE_METHODS else ecriture)

    _Droit.__name__ = f"Droit{module.title()}"
    return _Droit


def nom(u):
    return (u.get_full_name() or u.username) if u else None


class MoiView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request):
        u = request.user
        f = sorted(services.fonctions_de(u))
        return Response({"membre": services.membre_dfir(u), "fonctions": [{"code": c, "libelle": services.LIBELLES_FONCTIONS[c]} for c in f], "droits": services.droits_de(u),
                         "modules": [{"code": c, "libelle": l} for c, l in MODULES], "niveaux": [{"valeur": v, "libelle": l} for v, l in NIVEAUX]})


class AgentsView(APIView):
    """Agents pouvant recevoir une fonction DFIR : agents de la DFIR et agents ayant déjà une fonction (les autres se recherchent par nom)."""

    permission_classes = [droit("ADMINISTRATION")]

    def get(self, request):
        q = request.query_params.get("search", "").strip()
        qs = User.objects.filter(is_active=True).select_related("profile__direction", "profile__service")
        if q:
            qs = qs.filter(Q(first_name__icontains=q) | Q(last_name__icontains=q) | Q(username__icontains=q))
        else:
            qs = qs.filter(Q(profile__direction__nom=services.NOM_DFIR) | Q(fonctions_dfir__isnull=False)).distinct()
        res = []
        for u in qs.order_by("last_name", "first_name")[:200]:
            p = getattr(u, "profile", None)
            res.append({"id": u.pk, "nom": nom(u), "role": p.role if p else None, "direction": p.direction.nom if p and p.direction_id else None,
                        "service": p.service.nom if p and p.service_id else None, "fonctions": sorted(services.fonctions_de(u))})
        return Response(res)


class AffectationSerializer(serializers.ModelSerializer):
    user_nom = serializers.SerializerMethodField()
    fonction_libelle = serializers.CharField(source="get_fonction_display", read_only=True)
    service_nom = serializers.CharField(source="service.nom", read_only=True, default=None)
    direction = serializers.SerializerMethodField()

    class Meta:
        model = AffectationFonction
        fields = ["id", "user", "user_nom", "direction", "fonction", "fonction_libelle", "service", "service_nom", "date_debut", "date_fin", "actif"]

    def get_user_nom(self, o):
        return nom(o.user)

    def get_direction(self, o):
        p = getattr(o.user, "profile", None)
        return p.direction.nom if p and p.direction_id else None

    def validate(self, attrs):
        d, f = attrs.get("date_debut"), attrs.get("date_fin")
        if d and f and f < d:
            raise serializers.ValidationError("La date de fin précède la date de début.")
        return attrs


class AffectationViewSet(AuditMixin, viewsets.ModelViewSet):
    queryset = AffectationFonction.objects.select_related("user__profile__direction", "service")
    serializer_class = AffectationSerializer
    permission_classes = [droit("ADMINISTRATION", 1, 4)]

    def get_queryset(self):
        qs, p = super().get_queryset(), self.request.query_params
        if p.get("fonction"):
            qs = qs.filter(fonction=p["fonction"])
        if p.get("user"):
            qs = qs.filter(user_id=p["user"])
        return qs

    def perform_create(self, serializer):
        serializer.save(attribue_par=self.request.user)


class DroitsView(APIView):
    """GET : matrice fonctions × modules. PUT : [{fonction, module, niveau}] (administration)."""

    permission_classes = [droit("ADMINISTRATION", 1, 4)]

    def get(self, request):
        m = {(d.fonction, d.module): d.niveau for d in DroitModule.objects.all()}
        return Response({"fonctions": [{"code": c, "libelle": l} for c, l in FONCTIONS], "modules": [{"code": c, "libelle": l} for c, l in MODULES],
                         "niveaux": [{"valeur": v, "libelle": l} for v, l in NIVEAUX], "matrice": {f: {mod: m.get((f, mod), 0) for mod, _ in MODULES} for f, _ in FONCTIONS}})

    def put(self, request):
        fonctions, modules = dict(FONCTIONS), dict(MODULES)
        changes = []
        for item in request.data if isinstance(request.data, list) else request.data.get("droits", []):
            f, mod, n = item.get("fonction"), item.get("module"), int(item.get("niveau", 0))
            if f not in fonctions or mod not in modules or n not in dict(NIVEAUX):
                raise ValidationError({"detail": "Fonction, module ou niveau invalide."})
            if f == "DFIR_ADMIN":
                raise ValidationError({"detail": "Les droits de l'administrateur fonctionnel ne sont pas modifiables."})
            if f == "DFIR_DIRECTEUR" and mod == "ADMINISTRATION" and n < 4:
                raise ValidationError({"detail": "Le directeur de la DFIR conserve l'administration (sinon plus personne ne peut gérer les droits)."})
            obj, _ = DroitModule.objects.get_or_create(fonction=f, module=mod)
            if obj.niveau != n:
                changes.append({"fonction": f, "module": mod, "avant": obj.niveau, "apres": n})
                obj.niveau = n
                obj.save(update_fields=["niveau"])
        journaliser(request, "UPDATE", modele="dfir_socle.DroitModule", objet_id="matrice", objet_repr="Matrice des droits DFIR", changements={"modifications": changes})
        return self.get(request)


class ReferentielSerializer(serializers.ModelSerializer):
    type_libelle = serializers.CharField(source="get_type_referentiel_display", read_only=True)

    class Meta:
        model = Referentiel
        fields = ["id", "type_referentiel", "type_libelle", "code", "libelle", "description", "ordre", "actif"]

    def validate_code(self, v):
        return "".join(ch for ch in v.upper().replace(" ", "_") if ch.isalnum() or ch == "_")[:40]


class ReferentielLecture(permissions.BasePermission):
    """Lecture : tout utilisateur connecté (les listes servent aux formulaires et au portail). Écriture : administration DFIR (validation)."""

    def has_permission(self, request, view):
        u = request.user
        if not (u and u.is_authenticated):
            return False
        return True if request.method in permissions.SAFE_METHODS else services.peut(u, "ADMINISTRATION", 3)


class ReferentielViewSet(AuditMixin, viewsets.ModelViewSet):
    queryset = Referentiel.objects.all()
    serializer_class = ReferentielSerializer
    permission_classes = [ReferentielLecture]

    def get_queryset(self):
        qs, p = super().get_queryset(), self.request.query_params
        if p.get("type"):
            qs = qs.filter(type_referentiel=p["type"])
        if p.get("actif") == "1":
            qs = qs.filter(actif=True)
        return qs

    @action(detail=False, methods=["get"])
    def types(self, request):
        return Response([{"code": c, "libelle": l, "nombre": Referentiel.objects.filter(type_referentiel=c).count()} for c, l in TYPES_REFERENTIEL])

    def destroy(self, request, *args, **kwargs):
        raise ValidationError({"detail": "Une valeur de référentiel se désactive (elle peut être utilisée dans des dossiers)."})


class EtapeDfirSerializer(serializers.ModelSerializer):
    fonction_libelle = serializers.SerializerMethodField()

    class Meta:
        model = EtapeCircuit
        fields = ["id", "ordre", "libelle", "approbateur", "fonction", "fonction_libelle", "delai_jours", "delegable"]

    def get_fonction_libelle(self, o):
        return services.LIBELLES_FONCTIONS.get(o.fonction) if o.approbateur == "FONCTION" else o.get_approbateur_display()


class CircuitsView(APIView):
    """Circuits de validation DFIR (codes DFIR_*) : consultation, et modification des étapes par l'administration DFIR."""

    permission_classes = [droit("ADMINISTRATION", 1, 4)]

    def get(self, request):
        return Response([{"id": c.pk, "code": c.code, "libelle": c.libelle, "description": c.description, "actif": c.actif,
                          "etapes": EtapeDfirSerializer(c.etapes.order_by("ordre"), many=True).data} for c in CircuitValidation.objects.filter(code__startswith="DFIR_").order_by("code")])

    def patch(self, request):
        e = EtapeCircuit.objects.filter(pk=request.data.get("etape"), circuit__code__startswith="DFIR_").select_related("circuit").first()
        if e is None:
            raise ValidationError({"detail": "Étape DFIR introuvable."})
        d = request.data
        if "fonction" in d:
            if d["fonction"] == "DG":
                e.approbateur, e.fonction = "DG", ""
            elif d["fonction"] in services.LIBELLES_FONCTIONS:
                e.approbateur, e.fonction = "FONCTION", d["fonction"]
            else:
                raise ValidationError({"fonction": "Fonction invalide."})
        if "delai_jours" in d:
            v = d["delai_jours"]
            if v not in (None, "") and (int(v) < 1 or int(v) > 90):
                raise ValidationError({"delai_jours": "Délai entre 1 et 90 jours (vide = sans délai)."})
            e.delai_jours = int(v) if v not in (None, "") else None
        for champ in ("libelle", "delegable"):
            if champ in d:
                setattr(e, champ, d[champ])
        e.save()
        journaliser(request, "UPDATE", e, changements={k: str(v) for k, v in d.items()})
        return Response(EtapeDfirSerializer(e).data)


class RetardsView(APIView):
    permission_classes = [droit("PILOTAGE")]

    def get(self, request):
        return Response(services.retards())


class JournalView(APIView):
    """Journal des opérations DFIR (modules dfir_*) et des validations des circuits DFIR."""

    permission_classes = [droit("ADMINISTRATION", 3)]

    def get(self, request):
        from workflow.models import InstanceValidation

        p = request.query_params
        ids_inst = [str(i) for i in InstanceValidation.objects.filter(circuit__code__startswith="DFIR_").values_list("pk", flat=True)]
        ids_etapes = [str(i) for i in EtapeCircuit.objects.filter(circuit__code__startswith="DFIR_").values_list("pk", flat=True)]
        qs = JournalOperation.objects.filter(Q(modele__startswith="dfir") | Q(modele="workflow.InstanceValidation", objet_id__in=ids_inst) | Q(modele="workflow.EtapeCircuit", objet_id__in=ids_etapes))
        if p.get("action"):
            qs = qs.filter(action=p["action"])
        if p.get("search"):
            qs = qs.filter(Q(objet_repr__icontains=p["search"]) | Q(acteur_nom__icontains=p["search"]))
        return Response([{"id": j.pk, "date": j.created_at, "acteur": j.acteur_nom, "action": j.get_action_display(), "modele": j.modele, "objet": j.objet_repr, "changements": j.changements, "ip": j.ip}
                         for j in qs.order_by("-created_at")[:300]])
