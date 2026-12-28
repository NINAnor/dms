import json
import re
import traceback
import uuid
from pathlib import PurePosixPath
from urllib.parse import urlencode

import requests
import rules
from autoslug import AutoSlugField
from django.contrib.gis.db import models as gis_models
from django.contrib.gis.geos import GEOSGeometry, Polygon
from django.core.exceptions import ValidationError
from django.core.serializers.json import DjangoJSONEncoder
from django.db import connection, models, transaction
from django.urls import reverse
from django.utils import timezone as tz
from django.utils.functional import cached_property
from django.utils.timezone import now
from django.utils.translation import gettext as _
from django_jsonform.models.fields import ArrayField
from django_jsonform.models.fields import JSONField as JSONBField
from django_lifecycle import AFTER_SAVE, LifecycleModelMixin, hook
from django_lifecycle.conditions import WhenFieldHasChanged
from model_utils.managers import InheritanceManager
from osgeo import gdal  # type: ignore[import]
from procrastinate.contrib.django import app
from rules.contrib.models import RulesModel
from taggit.managers import TaggableManager

from dms.core.models import GenericStringTaggedItem

from .conf import settings
from .enums import RelationshipType
from .rules import (
    dataset_in_user_projects,
    resource_in_user_projects,
)
from .schemas import dataset_metadata

gdal.UseExceptions()


class Dataset(RulesModel):
    id = models.CharField(primary_key=True, default=uuid.uuid4)
    version = models.CharField(null=True, blank=True)
    title = models.CharField()
    name = AutoSlugField(populate_from="title")
    project = models.ForeignKey(
        "projects.Project",
        on_delete=models.PROTECT,
        related_name="datasets",
        null=True,
        db_constraint=False,
    )
    created_at = models.DateTimeField(
        db_default=models.functions.Now(),
        verbose_name=_("Created at"),
        blank=True,
    )
    last_modified_at = models.DateTimeField(
        auto_now=True, verbose_name=_("Last modified at")
    )
    metadata = JSONBField(
        schema=dataset_metadata.schema, default=dict, encoder=DjangoJSONEncoder
    )
    embargo_end_date = models.DateField(null=True, blank=True)
    contributors = models.ManyToManyField(
        "users.User", through="DatasetContribution", blank=True
    )
    tags = TaggableManager(through=GenericStringTaggedItem, blank=True)

    extent = gis_models.GeometryField(
        null=True,
        blank=True,
        verbose_name="Spatial Extent",
    )

    def __str__(self):
        return self.title

    def get_absolute_url(self):
        return reverse("datasets:dataset_detail", kwargs={"pk": self.pk})

    def clone(self):
        """
        Create a clone of the current dataset.
        """
        old_instance = self

        # Create new instance with a new UUID
        new_instance = Dataset.objects.create(
            title=self.title,
            version=self.version,
            project=self.project,
            metadata=self.metadata,
            embargo_end_date=self.embargo_end_date,
        )

        # Copy many-to-many relationships
        # Tags
        for tag in old_instance.tags.all():
            new_instance.tags.add(tag)

        # Contributors (through DatasetContribution)
        for contribution in old_instance.contributor_roles.all():
            DatasetContribution.objects.create(
                dataset=new_instance, user=contribution.user, roles=contribution.roles
            )

        return new_instance

    def compute_extent(self):
        """
        Compute the union of the extents of all resources and update the dataset extent.
        """
        self.extent = None
        for r in self.resources.exclude(extent=None):
            if self.extent:
                self.extent = self.extent.union(r.extent)
            else:
                self.extent = r.extent

        if self.extent:
            self.extent = Polygon.from_bbox(self.extent.extent)

        self.save(update_fields=["extent"])

    @cached_property
    def under_embargo(self):
        return (
            self.embargo_end_date
            and self.embargo_end_date > tz.localtime(tz.now()).date()
        )

    def _validate_storage(self, storage):
        """Raise ``ValidationError`` unless ``storage`` is one of this dataset's
        project's ``available_storages`` (explicitly assigned or global)."""
        available_storages = (
            self.project.available_storages if self.project_id else None
        )
        if not available_storages or storage not in available_storages:
            raise ValidationError(
                f"Storage {storage} is not available for project {self.project_id}"
            )

    def confirm_upload(self, storage, key, **context):
        """Confirm a direct-to-storage upload and create or update the
        ``Resource``.

        This is a plain HTTP client-driven callback, not an S3 event
        notification, so it cannot be trusted blindly: it performs a
        server-side ``head_object`` call against ``storage`` to verify the
        object actually exists before creating anything. A ``Resource`` with
        ``storage`` and ``key`` set *is* its own confirmed state -- there is
        no separate boolean or audit-log field.

        ``key`` is the raw, unrendered key as the client knows it (e.g. the
        filename); it gets rendered through ``storage``'s prefix template
        (via ``get_s3_path``) into the actual S3 key, which is what's stored
        on the ``Resource`` and used to detect re-uploads: re-uploading to
        the same resolved S3 key (e.g. the same filename uploaded twice)
        updates the existing ``Resource`` instead of creating a duplicate.
        """
        self._validate_storage(storage)

        if not storage.head_object(key, **context):
            raise ValidationError(
                f"Object {key!r} was not found in storage {storage}; "
                "upload could not be confirmed."
            )

        resolved_key = storage.get_s3_path(key, **context)
        uri = storage.get_http_url(key, **context)
        title = PurePosixPath(resolved_key).name

        resource = self.resources.filter(storage=storage, key=resolved_key).first()
        if resource is not None:
            resource.uri = uri
            resource.title = title
            resource.save(update_fields=["uri", "title"])
            return resource

        return self.resources.create(
            id=uuid.uuid4(),
            storage=storage,
            key=resolved_key,
            uri=uri,
            title=title,
        )

    class Meta:
        rules_permissions = {
            "add": rules.is_authenticated,
            "view": rules.always_allow,
            "change": dataset_in_user_projects,
            "delete": dataset_in_user_projects,
        }


class DatasetRelationship(RulesModel):
    pk = models.CompositePrimaryKey("source_id", "target_id", "type")
    uuid = models.UUIDField(db_default=models.Func(function="gen_random_uuid"))
    source = models.ForeignKey(
        "Dataset", on_delete=models.CASCADE, related_name="source_rels"
    )
    target = models.ForeignKey(
        "Dataset", on_delete=models.CASCADE, related_name="target_rels"
    )
    type = models.CharField(choices=RelationshipType.choices)

    class Meta:
        rules_permissions = {
            "add": rules.is_authenticated,
            "view": rules.always_allow,
            "change": rules.is_authenticated,
            "delete": rules.is_authenticated,
        }


class ContributionType(models.TextChoices):
    """
    https://datacite-metadata-schema.readthedocs.io/en/4.6/appendices/appendix-1/contributorType/
    """

    PROJECT_LEADER = "ProjectLeader", "Project Leader"
    DATA_MANAGER = "DataManager", "Data Manager"
    DATA_COLLECTOR = "DataCollector", "Data Collector"
    DATA_CURATOR = "DataCurator", "Data Curator"
    PROJECT_MANAGER = "ProjectManager", "Project Manager"
    CONTACT_PERSON = "ContactPerson", "Contact Person"
    OTHER = "Other", "Other"
    PROJECT_MEMBER = "ProjectMember", "Project Member"
    RESEARCHER = "Researcher", "Researcher"

    @classmethod
    def SCHEMA(self):
        return {
            "type": "array",
            "uniqueItems": True,
            "items": {
                "type": "string",
                "choices": [
                    {"label": label, "value": value}
                    for value, label in ContributionType.choices
                ],
            },
        }


class DatasetContribution(RulesModel):
    pk = models.CompositePrimaryKey("dataset_id", "user_id")
    uuid = models.UUIDField(db_default=models.Func(function="gen_random_uuid"))
    dataset = models.ForeignKey(
        "Dataset", on_delete=models.CASCADE, related_name="contributor_roles"
    )
    user = models.ForeignKey(
        "users.User", on_delete=models.PROTECT, related_name="dataset_contributions"
    )
    roles = ArrayField(models.CharField(choices=ContributionType), default=list)

    class Meta:
        rules_permissions = {
            "add": rules.is_authenticated,
            "view": rules.always_allow,
            "change": resource_in_user_projects,
            "delete": resource_in_user_projects,
        }


class Resource(LifecycleModelMixin, RulesModel):
    class Role(models.TextChoices):
        DATA = "data", "Data"
        PRESENTATION = "presentation", "Presentation"
        DOCUMENTATION = "documentation", "Documentation"
        METADATA = "metadata", "Metadata"
        RAW_DATA = "raw_data", "Raw Data"

    class AccessType(models.TextChoices):
        PUBLIC = "public", "Public"
        INTERNAL = "internal", "Internal"
        PERMISSION_REQUIRED = "permission_required", "Permission required"

    id = models.CharField(
        primary_key=True,
    )
    title = models.CharField(
        help_text="A name that describes the resource", default="", blank=True
    )
    description = models.CharField(default="", blank=True)
    uri = models.CharField(
        verbose_name="URI of the resource",
        help_text="",
    )
    storage = models.ForeignKey(
        "buckets.Storage",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="resources",
        db_constraint=False,
    )
    key = models.CharField(null=True, blank=True)
    dataset = models.ForeignKey(
        "Dataset", on_delete=models.CASCADE, related_name="resources"
    )
    created_at = models.DateTimeField(
        db_default=models.functions.Now(), verbose_name=_("Created at"), blank=True
    )
    last_modified_at = models.DateTimeField(
        auto_now=True, verbose_name=_("Last modified at")
    )
    metadata = models.JSONField(
        blank=True, null=True, encoder=DjangoJSONEncoder, verbose_name="GDAL Metadata"
    )
    role = models.CharField(blank=True, null=True, choices=Role.choices)
    access_type = models.CharField(
        blank=True, null=True, default=AccessType.INTERNAL, choices=AccessType.choices
    )

    user_metadata = models.JSONField(
        blank=True,
        null=True,
        encoder=DjangoJSONEncoder,
        verbose_name="User provided metadata",
    )

    last_sync = models.JSONField(null=True, blank=True, encoder=DjangoJSONEncoder)
    is_metadata_manual = models.BooleanField(
        default=False,
    )

    objects = InheritanceManager()
    tags = TaggableManager(through=GenericStringTaggedItem, blank=True)

    extent = gis_models.GeometryField(null=True, blank=True)
    # metadata_url = models.URLField(
    #     null=True, blank=True, help_text="URL to the xml file holding the metadata"
    # )

    class Meta:
        rules_permissions = {
            "add": rules.is_authenticated,
            "view": rules.always_allow,
            "change": resource_in_user_projects,
            "delete": resource_in_user_projects,
        }

    def __str__(self):
        return self.title

    def get_absolute_url(self):
        return reverse(
            "datasets:resource_detail",
            kwargs={"pk": self.pk, "dataset_pk": self.dataset_id},
        )

    @property
    def detail_url(self):
        self.__class__.objects.get_subclass(id=self.pk).get_absolute_url()

    @property
    def type(self):
        return None

    def _get_http_headers(self):
        """Extract Last-Modified and ETag headers for HTTP resources."""
        if not self.uri.startswith("http"):
            return {}

        try:
            response = requests.head(self.uri, timeout=30)
            headers = {}

            if "Last-Modified" in response.headers:
                headers["last_modified"] = response.headers["Last-Modified"]

            return headers
        except requests.RequestException:
            return {}

    def infer_metadata(self, deferred=True):
        """
        Infer the metadata of the resource. For generic resources this
        only checks if the uri supports HTTP protocol and in case extracts
        the http headers using the HEAD method.
        """
        if self.is_metadata_manual:
            return

        if deferred:
            app.configure_task(name="dms.datasets.tasks.infer_metadata_task").defer(
                resource_id=self.pk
            )
            return

        http_headers = self._get_http_headers()
        if http_headers:
            if not self.metadata:
                self.metadata = {}
            self.metadata["http_headers"] = http_headers
            self.last_sync = {"timestamp": now(), "status": "ok"}
            self.save(update_fields=["metadata", "last_sync"])

    @hook(
        AFTER_SAVE,
        condition=WhenFieldHasChanged("uri", has_changed=True),
        on_commit=True,
    )
    def populate(self):
        """
        Automatically infer metadata when the URI changes

        **NOTE**: this is triggered by LifecycleModelMixin after saving the model
        """
        self.__class__.objects.get_subclass(id=self.pk).infer_metadata()

    def get_edit_url(self):
        return reverse(
            "datasets:resource_update",
            kwargs={"dataset_pk": self.dataset_id, "pk": self.pk},
        )

    @property
    def edit_url(self):
        return self.__class__.objects.get_subclass(id=self.pk).get_edit_url()

    def move_to_storage(self, target_storage):
        """Move this resource's file to a different storage.

        Validates that the target storage is allowed for the resource's
        dataset/project, rejects moves to the current storage, and enqueues
        a background task to perform the actual file move.

        Args:
            target_storage: Target buckets.Storage instance

        Raises:
            ValidationError: If target_storage is not allowed or is the same
                as the current storage
        """
        if not self.storage or not self.key:
            raise ValidationError("Cannot move a resource without storage and key set")

        if self.storage_id == target_storage.id:
            raise ValidationError("Target storage is the same as current storage")

        self.dataset._validate_storage(target_storage)

        # Enqueue background task
        app.configure_task(
            name="dms.datasets.tasks.move_resource_to_storage_task"
        ).defer(
            resource_id=self.pk,
            target_storage_id=target_storage.id,
        )

    @transaction.atomic()
    def to_class(self, cls):
        """
        Convert the current resource to another subclass of Resource.

        Args:
            cls (Type[Resource]): The desired subclass to convert to.
        Raises:
            TypeError: If the desired class is not a subclass of Resource.
        """
        cursor = connection.cursor()
        if cls != self.__class__:
            if issubclass(cls, Resource):
                # make sure that the desired class is an instance of resource
                if cls == Resource:
                    # If the desidered class is Resource
                    cursor.execute(
                        f"DELETE FROM {self.__class__._meta.db_table} WHERE resource_ptr_id = %s",  # noqa: E501, S608
                        [self.pk],
                    )
                    Resource.objects.get(pk=self.pk).infer_metadata()
                elif self.__class__ == Resource:
                    # make sure that the current class is Resource and not a subclass
                    child = cls()
                    child.resource_ptr = self
                    child.__dict__.update(self.__dict__)
                    child.save()
                    child.infer_metadata()
                else:
                    cursor.execute(
                        f"DELETE FROM {self.__class__._meta.db_table} WHERE resource_ptr_id = %s",  # noqa: E501, S608
                        [self.pk],
                    )
                    child = cls()
                    child.resource_ptr = self
                    child.__dict__.update(self.__dict__)
                    child.save()
                    child.infer_metadata()
            else:
                raise TypeError(f"{cls} is not a subclass of {self.__class__}")
        else:
            return


class MapResource(Resource):
    class Type(models.TextChoices):
        NINA = "nina", "Nina Map configuration"
        URL = "url", "Link to a published map"

    map_type = models.CharField(default=Type.URL, choices=Type.choices)

    def get_edit_url(self):
        return reverse(
            "datasets:mapresource_update",
            kwargs={"dataset_pk": self.dataset_id, "pk": self.pk},
        )

    @property
    def type(self):
        return "map"


class RasterResource(Resource):
    @property
    def type(self):
        return "raster"

    titiler = models.JSONField(
        default=dict, verbose_name="Titiler configuration", blank=True
    )

    def _preview_titiler_params(self):
        params = {
            **self.titiler,
            "url": self.uri,
        }
        if len(self.metadata["bands"]) > 1:
            params = [(k, v) for k, v in params.items()] + [
                (
                    "bidx",
                    f"{band['band']}",
                )
                for band in self.metadata["bands"]
                if band.get("colorInterpretation") in ["Red", "Green", "Blue"]
            ]
        else:
            params["colormap_name"] = "viridis"

            params = (
                [(k, v) for k, v in params.items()]
                + [
                    (
                        "rescale",
                        f"{band.get('minimum', 0)},{band.get('maximum', 1)}",
                    )
                    for band in self.metadata["bands"]
                ]
                + [
                    (
                        "bidx",
                        f"{band['band']}",
                    )
                    for band in self.metadata["bands"]
                ]
            )
        return params

    @property
    def preview_url(self):
        """Return a preview image URL from TiTiler."""
        return (
            settings.DATASETS_TITILER_URL
            + "/cog/preview/?"
            + urlencode(self._preview_titiler_params())
        )

    @property
    def preview_tilejson_url(self):
        """Return a Web Mercator TileJSON URL from TiTiler for MapLibre."""
        params = self._preview_titiler_params()
        if not any(name == "minzoom" for name, _ in params):
            params.append(("minzoom", "0"))
        return (
            settings.DATASETS_TITILER_URL
            + "/cog/WebMercatorQuad/tilejson.json?"
            + urlencode(params)
        )

    def infer_metadata(self, deferred=True):
        """
        Infer the metadata of the resuurce using GDAL.

        Args:
            deferred (bool): should the inference be executed in a deferred task?
        """
        if self.is_metadata_manual:
            return

        if deferred:
            app.configure_task(name="dms.datasets.tasks.infer_metadata_task").defer(
                resource_id=self.pk
            )
            return

        if not re.search(r"^https?://", self.uri):
            self.last_sync = {
                "status": "not started",
                "timestamp": now(),
                "error": "resource is not reachable",
                "warnings": [],
            }
            self.metadata = {}
            self.save(update_fields=["last_sync", "metadata"])
            return

        try:
            # Disable permenent auxillary files to prevent GDAL
            # creating a stats file with a remote resource
            uri = f"/vsicurl/{self.uri}" if self.uri.startswith("http") else self.uri
            with gdal.config_options({"GDAL_PAM_ENABLED": "NO"}):
                with gdal.Run(
                    "raster",
                    "info",
                    input=uri,
                    approx_stats=True,
                ) as alg:
                    metadata = alg.Output()
                    # Add HTTP headers to metadata if present
                    http_headers = self._get_http_headers()
                    if http_headers:
                        metadata["http_headers"] = http_headers

                    self.metadata = metadata
                    self.last_sync = {"timestamp": now(), "status": "ok"}
                    self.save(update_fields=["metadata", "last_sync"])
        except Exception as e:
            self.last_sync = {
                "status": "fail",
                "timestamp": now(),
                "error": str(e),
                "warnings": [],
            }
            self.metadata = {}
            self.save(update_fields=["last_sync", "metadata"])

    @hook(
        AFTER_SAVE,
        condition=WhenFieldHasChanged("metadata", has_changed=True),
    )
    def _extract_from_metadata(self):
        if not self.last_sync:
            self.last_sync = {
                "status": "never",
                "warnings": [],
            }
        try:
            self.extent = GEOSGeometry(json.dumps(self.metadata.get("wgs84Extent")))
            self.save(update_fields=["extent"])
        except Exception:
            self.last_sync["warnings"].append(traceback.format_exc())
            self.save(update_fields=["last_sync"])

    def get_edit_url(self):
        return reverse(
            "datasets:rasterresource_update",
            kwargs={"dataset_pk": self.dataset_id, "pk": self.pk},
        )


class DataTable(gis_models.Model):
    pk = models.CompositePrimaryKey("resource", "name")
    name = models.CharField()
    fields = JSONBField(default=list)
    metadata = JSONBField(default=dict)
    count = models.IntegerField(default=0)
    geometryFields = JSONBField(null=True, blank=True)
    resource = models.ForeignKey(
        "Resource", on_delete=models.CASCADE, related_name="data_tables"
    )
    extent = gis_models.GeometryField(null=True, blank=True)

    @property
    def is_spatial(self):
        return self.extent is not None

    @property
    def id(self):
        return f"{self.resource_id}__{self.name}"

    @property
    def title(self):
        return f"{self.resource.title} - {self.name}"


class TabularResource(Resource):
    @property
    def type(self):
        return "tabular"

    @property
    def has_vector_geometry(self):
        layers = (self.metadata or {}).get("layers")
        return isinstance(layers, list) and any(
            isinstance(layer, dict) and bool(layer.get("geometryFields"))
            for layer in layers
        )

    @property
    def has_vector_preview(self):
        metadata = self.metadata or {}
        return self.has_vector_geometry or metadata.get("driverShortName") == "CSV"

    def infer_metadata(self, deferred=True):
        """
        Infer the metadata of the resuurce using GDAL.

        Args:
            deferred (bool): should the inference be executed in a deferred task?
        """
        if self.is_metadata_manual:
            return

        if deferred:
            app.configure_task(name="dms.datasets.tasks.infer_metadata_task").defer(
                resource_id=self.pk
            )
            return

        if not re.search(r"^https?://", self.uri):
            self.last_sync = {
                "status": "not started",
                "timestamp": now(),
                "error": "resource is not reachable",
                "warnings": [],
            }
            self.metadata = {}
            self.save(update_fields=["last_sync", "metadata"])
            return

        try:
            with gdal.Run(
                "vector",
                "info",
                input=self.uri,
            ) as alg:
                metadata = alg.Output()

                # Add HTTP headers to metadata if present
                http_headers = self._get_http_headers()
                if http_headers:
                    metadata["http_headers"] = http_headers

                self.metadata = metadata
                self.last_sync = {"timestamp": now(), "status": "ok", "warnings": []}

                self.save(
                    update_fields=[
                        "metadata",
                        "last_sync",
                    ]
                )

        except Exception as e:
            self.last_sync = {
                "status": "fail",
                "timestamp": now(),
                "error": str(e),
                "warnings": [],
            }
            self.metadata = {}
            self.save(update_fields=["last_sync", "metadata"])

    def get_edit_url(self):
        return reverse(
            "datasets:tabularresource_update",
            kwargs={"dataset_pk": self.dataset_id, "pk": self.pk},
        )

    @hook(
        AFTER_SAVE,
        condition=WhenFieldHasChanged("metadata", has_changed=True),
    )
    def _extract_from_metadata(self):
        """
        Extract from GDAL's ogrinfo output the:
        - layers, with structure and CRS
        - extent
        """
        if not self.last_sync:
            self.last_sync = {
                "status": "never",
                "warnings": [],
            }

        with transaction.atomic():
            layers = self.metadata.get("layers", [])

            tables = []
            coverage = None
            for layer in layers:
                geometries = layer.get("geometryFields", [])
                extent = None

                try:
                    if len(geometries):
                        geom = geometries[0]

                        extent = Polygon.from_bbox(geom.get("extent"))
                        extent.srid = int(
                            geom.get("coordinateSystem")
                            .get("projjson")
                            .get("id")
                            .get("code")
                        )

                        if extent.srid != 4326:
                            extent.transform(4326)

                        coverage = extent if not coverage else coverage.union(extent)
                except Exception:
                    self.last_sync["warnings"].append(traceback.format_exc())

                tables.append(
                    DataTable(
                        name=layer.get("name").replace("_gdal_http_", ""),
                        fields=layer.get("fields", []),
                        metadata=layer.get("metadata", {}),
                        resource=self,
                        count=layer.get("featureCount"),
                        geometryFields=geometries,
                        extent=extent,
                    )
                )

            DataTable.objects.filter(resource=self).delete()
            DataTable.objects.bulk_create(tables)

            self.extent = coverage
            self.save(update_fields=["extent", "last_sync"])


class PartitionedResource(Resource):
    """
    A resource that is represented by the union of multiple files.
    NOTE: GDAL does not support partioned datasets in vsis3
    TODO: this class is a work-in-progress
    """

    endpoint = models.CharField(null=True, blank=True)
    https = models.BooleanField(null=True, blank=True)
    path_style = models.CharField(
        choices=[("path", "path"), ("virtual", "virtual")], null=True, blank=True
    )

    @property
    def type(self):
        return "partitioned"

    def get_edit_url(self):
        return reverse(
            "datasets:partitionedresource_update",
            kwargs={"dataset_pk": self.dataset_id, "pk": self.pk},
        )
