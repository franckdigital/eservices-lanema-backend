"""API du lot A1 (/api/labo/referentiels/). Droits du portail du laboratoire : referentiels.view, referentiels.manage, referentiels.valider."""
from datetime import date

from django.db.models import ProtectedError, Q
from django.http import FileResponse
from django.shortcuts import get_object_or_404
from rest_framework import mixins, permissions, status, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.parsers import FormParser, JSONParser, MultiPartParser
from rest_framework.response import Response
from rest_framework.views import APIView

from clients.permissions_catalog import user_has_permission
from qualite.models import TypeEchantillon
from workflow.audit import AuditMixin, journaliser

from . import services
from .models import (DomaineAnalyse, EtapeProtocole, FamilleAnalyse, ImportFichier, LimiteApplicable, Matrice, MethodeAnalyse, ModeleFiche, Norme, ParametreAnalytique, ParametreMethode,
                     UniteMesure, VersionMethode, VersionModeleFiche)
from .serializers import (TypeEchantillonSerializer, DomaineSerializer, EtapeSerializer, FamilleSerializer, ImportSerializer, LimiteSerializer, MatriceSerializer, MethodeSerializer, ModeleSerializer, NormeSerializer,
                          ParametreMethodeSerializer, ParametreSerializer, UniteSerializer, VersionModeleSerializer, VersionSerializer)


class Droit(permissions.BasePermission):
    """Lecture : referentiels.view ; écriture : referentiels.manage. La validation exige en plus referentiels.valider (contrôlée dans l'action)."""

    def has_permission(self, request, view):
        u = request.user
        if not (u and u.is_authenticated):
            return False
        if request.method in permissions.SAFE_METHODS:
            return user_has_permission(u, "referentiels.view")
        if getattr(view, "action", None) in ACTIONS_VALIDEUR:  # un valideur (ex. sous-directeur) n'a pas forcément le droit de rédiger
            return user_has_permission(u, "referentiels.valider")
        return user_has_permission(u, "referentiels.manage")


ACTIONS_VALIDEUR = ("valider", "rejeter", "abroger")


def exiger_validation(user):
    if not user_has_permission(user, "referentiels.valider"):
        raise PermissionDenied("Seul un responsable habilité peut valider les référentiels du laboratoire.")


class Base(AuditMixin, viewsets.ModelViewSet):
    permission_classes = [Droit]
    recherche = ()
    filtres = ()

    def get_queryset(self):
        qs, p = super().get_queryset(), self.request.query_params
        for f in self.filtres:
            if p.get(f) not in (None, ""):
                qs = qs.filter(**{f: p[f]})
        if p.get("q") and self.recherche:
            cond = Q()
            for champ in self.recherche:
                cond |= Q(**{f"{champ}__icontains": p["q"]})
            qs = qs.filter(cond)
        return qs

    def destroy(self, request, *args, **kwargs):
        try:
            return super().destroy(request, *args, **kwargs)
        except ProtectedError:
            raise ValidationError({"detail": "Cet élément est utilisé ailleurs : désactivez-le plutôt que de le supprimer."})


class DomaineViewSet(Base):
    queryset = DomaineAnalyse.objects.all()
    serializer_class = DomaineSerializer


class FamilleViewSet(Base):
    queryset = FamilleAnalyse.objects.select_related("domaine", "laboratoire")
    serializer_class = FamilleSerializer
    filtres, recherche = ("domaine", "laboratoire", "actif"), ("libelle", "code")


class UniteViewSet(Base):
    queryset = UniteMesure.objects.all()
    serializer_class = UniteSerializer
    recherche = ("symbole", "libelle")


class TypeEchantillonViewSet(Base):
    """Natures d'échantillon (eau, aliment, sol...) auxquelles se rattachent les matrices."""
    queryset = TypeEchantillon.objects.all()
    serializer_class = TypeEchantillonSerializer
    recherche = ("nom",)


class MatriceViewSet(Base):
    queryset = Matrice.objects.select_related("type_echantillon")
    serializer_class = MatriceSerializer
    recherche = ("libelle", "code")


class ParametreViewSet(Base):
    queryset = ParametreAnalytique.objects.select_related("domaine", "famille", "unite_defaut")
    serializer_class = ParametreSerializer
    filtres, recherche = ("domaine", "famille", "actif", "type_resultat"), ("libelle", "code")


class NormeViewSet(Base):
    queryset = Norme.objects.select_related("remplacee_par")
    serializer_class = NormeSerializer
    filtres, recherche = ("portee", "statut", "actif"), ("reference", "intitule", "organisme")


# ---------------------------------------------------------------- Méthodes et versions
class MethodeViewSet(Base):
    queryset = MethodeAnalyse.objects.select_related("domaine").prefetch_related("laboratoires", "versions__redigee_par", "versions__validee_par", "versions__parametres", "versions__etapes")
    serializer_class = MethodeSerializer
    filtres, recherche = ("domaine", "accreditee", "actif", "laboratoires"), ("code", "intitule")

    def create(self, request, *args, **kwargs):
        s = self.get_serializer(data=request.data)
        s.is_valid(raise_exception=True)
        d = dict(s.validated_data)
        m, v = services.creer_methode(request.user, d, {k: request.data.get(k, "") for k in ("principe", "domaine_application", "precautions")})
        journaliser(request, "CREATE", m, changements={"version": v.numero})
        return Response(self.get_serializer(m).data, status=status.HTTP_201_CREATED)

    @action(detail=True, methods=["post"], url_path="nouvelle-version")
    def nouvelle_version(self, request, pk=None):
        m = self.get_object()
        v = services.nouvelle_version(m, request.user, request.data.get("motif", ""))
        journaliser(request, "CREATE", v, changements={"methode": m.code, "numero": v.numero})
        return Response(VersionSerializer(v).data, status=status.HTTP_201_CREATED)

    @action(detail=False, methods=["get"], url_path="en-vigueur")
    def en_vigueur(self, request):
        """Version de chaque méthode applicable à une date (?date=AAAA-MM-JJ), pour retrouver la méthode utilisée à l'époque d'une analyse."""
        try:
            jour = date.fromisoformat(request.query_params["date"]) if request.query_params.get("date") else None
        except ValueError:
            raise ValidationError({"date": "Date invalide (AAAA-MM-JJ)."})
        out = []
        for m in self.filter_queryset(self.get_queryset()):
            v = services.version_en_vigueur(m, jour)
            if v:
                out.append({"methode": m.code, "intitule": m.intitule, "version": v.numero, "date_effet": v.date_effet, "version_id": v.pk})
        return Response(out)


class VersionViewSet(AuditMixin, mixins.RetrieveModelMixin, mixins.UpdateModelMixin, viewsets.GenericViewSet):
    queryset = VersionMethode.objects.select_related("methode", "redigee_par", "validee_par").prefetch_related("etapes", "parametres__parametre", "parametres__unite", "normes")
    serializer_class = VersionSerializer
    permission_classes = [Droit]
    http_method_names = ["get", "patch", "post", "head", "options"]

    def perform_update(self, serializer):
        services._brouillon(serializer.instance)
        super().perform_update(serializer)

    def _agir(self, request, fn, *args):
        v = fn(self.get_object(), request.user, *args)
        journaliser(request, "UPDATE", v, changements={"statut": v.statut, "methode": v.methode.code, "numero": v.numero})
        return Response(VersionSerializer(v).data)

    @action(detail=True, methods=["post"])
    def soumettre(self, request, pk=None):
        return self._agir(request, services.soumettre_version)

    @action(detail=True, methods=["post"])
    def valider(self, request, pk=None):
        exiger_validation(request.user)
        effet = None
        if request.data.get("date_effet"):
            try:
                effet = date.fromisoformat(str(request.data["date_effet"]))
            except ValueError:
                raise ValidationError({"date_effet": "Date invalide."})
        return self._agir(request, services.valider_version, effet)

    @action(detail=True, methods=["post"])
    def rejeter(self, request, pk=None):
        exiger_validation(request.user)
        return self._agir(request, services.rejeter_version, request.data.get("motif", ""))


class SousElementViewSet(AuditMixin, mixins.CreateModelMixin, mixins.UpdateModelMixin, mixins.DestroyModelMixin, mixins.ListModelMixin, viewsets.GenericViewSet):
    permission_classes = [Droit]

    def get_queryset(self):
        qs = super().get_queryset()
        return qs.filter(version_id=self.request.query_params["version"]) if self.request.query_params.get("version") else qs

    def _verifier(self, version):
        if version.statut != "BROUILLON":
            raise ValidationError({"detail": "La version n'est plus modifiable : créez une nouvelle version."})

    def perform_create(self, serializer):
        self._verifier(serializer.validated_data["version"])
        super().perform_create(serializer)

    def perform_update(self, serializer):
        self._verifier(serializer.instance.version)
        super().perform_update(serializer)

    def perform_destroy(self, instance):
        self._verifier(instance.version)
        super().perform_destroy(instance)


class EtapeViewSet(SousElementViewSet):
    queryset = EtapeProtocole.objects.all()
    serializer_class = EtapeSerializer


class ParametreMethodeViewSet(SousElementViewSet):
    queryset = ParametreMethode.objects.select_related("parametre", "unite")
    serializer_class = ParametreMethodeSerializer


# ---------------------------------------------------------------- Limites applicables
class LimiteViewSet(Base):
    queryset = LimiteApplicable.objects.select_related("parametre", "matrice", "norme", "unite", "saisi_par", "validee_par")
    serializer_class = LimiteSerializer
    filtres, recherche = ("parametre", "matrice", "norme", "statut"), ("parametre__libelle", "reference_texte", "norme__reference")

    def perform_create(self, serializer):
        l = LimiteApplicable(**{**serializer.validated_data, "saisi_par": self.request.user})
        services.controler_limite(l)
        serializer.save(saisi_par=self.request.user)
        journaliser(self.request, "CREATE", serializer.instance, changements={"parametre": l.parametre.libelle})
        services.limite_saisie(serializer.instance, self.request.user)

    def perform_update(self, serializer):
        services.controler_limite(LimiteApplicable(**{**{f.name: getattr(serializer.instance, f.name) for f in serializer.instance._meta.fields if f.name != "id"}, **serializer.validated_data}))
        super().perform_update(serializer)

    def destroy(self, request, *args, **kwargs):
        if self.get_object().statut != "BROUILLON":
            raise ValidationError({"detail": "Une limite validée ne se supprime pas : abrogez-la."})
        return super().destroy(request, *args, **kwargs)

    @action(detail=True, methods=["post"])
    def valider(self, request, pk=None):
        exiger_validation(request.user)
        l = services.valider_limite(self.get_object(), request.user)
        journaliser(request, "UPDATE", l, changements={"statut": "VALIDEE"})
        return Response(self.get_serializer(l).data)

    @action(detail=True, methods=["post"])
    def abroger(self, request, pk=None):
        exiger_validation(request.user)
        fin = None
        if request.data.get("date_fin"):
            try:
                fin = date.fromisoformat(str(request.data["date_fin"]))
            except ValueError:
                raise ValidationError({"date_fin": "Date invalide."})
        l = services.abroger_limite(self.get_object(), request.user, fin)
        journaliser(request, "UPDATE", l, changements={"statut": "ABROGEE", "date_fin": str(l.date_fin)})
        return Response(self.get_serializer(l).data)

    @action(detail=False, methods=["get"])
    def applicables(self, request):
        """Limites validées applicables à un paramètre (et une matrice) à une date : ?parametre=&matrice=&date="""
        p = request.query_params
        parametre = get_object_or_404(ParametreAnalytique, pk=p.get("parametre"))
        matrice = get_object_or_404(Matrice, pk=p["matrice"]) if p.get("matrice") else None
        try:
            jour = date.fromisoformat(p["date"]) if p.get("date") else None
        except ValueError:
            raise ValidationError({"date": "Date invalide (AAAA-MM-JJ)."})
        return Response(self.get_serializer(services.limites_applicables(parametre, matrice, jour), many=True).data)


# ---------------------------------------------------------------- Modèles de fiches et importation
class ModeleViewSet(Base):
    queryset = ModeleFiche.objects.select_related("methode", "laboratoire").prefetch_related("versions__depose_par", "versions__validee_par")
    serializer_class = ModeleSerializer
    filtres, recherche = ("type_document", "categorie", "methode", "laboratoire", "actif"), ("code", "titre")
    parser_classes = [JSONParser, FormParser, MultiPartParser]

    def perform_create(self, serializer):
        serializer.save(cree_par=self.request.user)
        journaliser(self.request, "CREATE", serializer.instance, changements={"code": serializer.instance.code})

    @action(detail=True, methods=["post"])
    def versions(self, request, pk=None):
        """Dépose un fichier : première version ou nouvelle version du modèle (brouillon, à valider par un autre responsable)."""
        fichier = request.FILES.get("fichier")
        if not fichier:
            raise ValidationError({"fichier": "Fichier requis."})
        v = services.deposer_version_modele(self.get_object(), fichier, request.user, request.data.get("commentaire", ""))
        journaliser(request, "CREATE", v, changements={"modele": v.modele.code, "numero": v.numero})
        return Response(VersionModeleSerializer(v).data, status=status.HTTP_201_CREATED)


class VersionModeleViewSet(AuditMixin, mixins.RetrieveModelMixin, mixins.DestroyModelMixin, viewsets.GenericViewSet):
    queryset = VersionModeleFiche.objects.select_related("modele", "depose_par", "validee_par")
    serializer_class = VersionModeleSerializer
    permission_classes = [Droit]

    def perform_destroy(self, instance):
        if instance.statut != "BROUILLON":
            raise ValidationError({"detail": "Seule une version en brouillon se supprime."})
        super().perform_destroy(instance)

    @action(detail=True, methods=["post"])
    def valider(self, request, pk=None):
        exiger_validation(request.user)
        v = services.valider_version_modele(self.get_object(), request.user)
        journaliser(request, "UPDATE", v, changements={"statut": "VALIDE", "modele": v.modele.code})
        return Response(self.get_serializer(v).data)

    @action(detail=True, methods=["get"])
    def telecharger(self, request, pk=None):
        v = self.get_object()
        journaliser(request, "OTHER", v, changements={"action": "téléchargement"})
        return FileResponse(v.fichier.open("rb"), as_attachment=True, filename=v.nom_original or f"{v.modele.code}-v{v.numero}")


class ImportViewSet(AuditMixin, mixins.CreateModelMixin, mixins.ListModelMixin, mixins.RetrieveModelMixin, viewsets.GenericViewSet):
    queryset = ImportFichier.objects.select_related("cree_par", "modele_version__modele")
    serializer_class = ImportSerializer
    permission_classes = [Droit]
    parser_classes = [MultiPartParser, FormParser]

    def create(self, request, *args, **kwargs):
        fichier = request.FILES.get("fichier")
        if not fichier:
            raise ValidationError({"fichier": "Fichier requis."})
        imp = services.importer(fichier, request.user, request.data.get("note", ""))
        journaliser(request, "CREATE", imp, changements={"fichier": imp.nom_original, "formules": imp.analyse.get("nb_formules")})
        return Response(self.get_serializer(imp).data, status=status.HTTP_201_CREATED)

    @action(detail=True, methods=["post"], parser_classes=[JSONParser])
    def rattacher(self, request, pk=None):
        imp = self.get_object()
        d = request.data
        modele = get_object_or_404(ModeleFiche, pk=d["modele"]) if d.get("modele") else None
        nouveau = None
        if modele is None:
            nouveau = {k: d.get(k) for k in ("code", "titre", "categorie") if d.get(k)}
            if d.get("methode"):
                nouveau["methode_id"] = d["methode"]
            if d.get("laboratoire"):
                nouveau["laboratoire_id"] = d["laboratoire"]
        v = services.rattacher_import(imp, request.user, modele, nouveau)
        journaliser(request, "UPDATE", imp, changements={"statut": "RATTACHE", "modele": v.modele.code})
        return Response(self.get_serializer(imp).data)

    @action(detail=True, methods=["post"], parser_classes=[JSONParser])
    def rejeter(self, request, pk=None):
        imp = self.get_object()
        if imp.statut != "ANALYSE":
            raise ValidationError({"detail": "Cet import a déjà été traité."})
        imp.statut, imp.note = "REJETE", (request.data.get("motif") or imp.note)[:255]
        imp.save(update_fields=["statut", "note"])
        journaliser(request, "UPDATE", imp, changements={"statut": "REJETE"})
        return Response(self.get_serializer(imp).data)


class ReferencesView(APIView):
    """Listes pour les formulaires et droits de l'utilisateur."""

    permission_classes = [Droit]

    def get(self, request):
        from laboratoires.models import Laboratoire
        from qualite.models import TypeEchantillon

        u = request.user
        return Response({
            "droits": {"gerer": user_has_permission(u, "referentiels.manage"), "valider": user_has_permission(u, "referentiels.valider")},
            "domaines": DomaineSerializer(DomaineAnalyse.objects.filter(actif=True), many=True).data,
            "familles": [{"id": f.pk, "libelle": f.libelle, "domaine": f.domaine_id} for f in FamilleAnalyse.objects.filter(actif=True)],
            "unites": [{"id": x.pk, "symbole": x.symbole, "libelle": x.libelle} for x in UniteMesure.objects.filter(actif=True)],
            "matrices": [{"id": x.pk, "libelle": x.libelle} for x in Matrice.objects.filter(actif=True)],
            "parametres": [{"id": x.pk, "libelle": x.libelle, "code": x.code, "domaine": x.domaine_id} for x in ParametreAnalytique.objects.filter(actif=True)],
            "normes": [{"id": x.pk, "reference": x.reference, "intitule": x.intitule, "statut": x.statut} for x in Norme.objects.filter(actif=True)],
            "laboratoires": [{"id": x.pk, "nom": x.nom, "code": x.code} for x in Laboratoire.objects.all()],
            "types_echantillon": [{"id": x.pk, "nom": x.nom} for x in TypeEchantillon.objects.filter(actif=True)],
            "methodes": [{"id": x.pk, "code": x.code, "intitule": x.intitule} for x in MethodeAnalyse.objects.filter(actif=True)],
            "categories_fiches": [{"code": c, "libelle": l} for c, l in ModeleFiche.CATEGORIES],
            "portees": [{"code": c, "libelle": l} for c, l in Norme.PORTEES],
            "types_resultat": [{"code": c, "libelle": l} for c, l in ParametreAnalytique.TYPES],
            "types_limite": [{"code": c, "libelle": l} for c, l in LimiteApplicable.TYPES],
        })
