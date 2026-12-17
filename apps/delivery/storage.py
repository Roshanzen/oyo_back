import os
from django.conf import settings
from django.core.files.storage import FileSystemStorage
from django.utils.deconstruct import deconstructible


@deconstructible
class PrivateDeliveryStorage(FileSystemStorage):
    """Stores sensitive rider KYC documents and delivery proofs outside public MEDIA_ROOT."""

    @property
    def base_location(self):
        return self._value_or_setting(self._location, str(settings.PRIVATE_STORAGE_ROOT))

    @property
    def location(self):
        return os.path.abspath(self.base_location)


private_delivery_storage = PrivateDeliveryStorage()
