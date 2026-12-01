"""In-memory fake of the Azure Blob SDK surface used by pipeline/cache (no Azure, no Azurite)."""
from datetime import datetime, timezone


class FakeProps:
	def __init__(self, data, etag):
		self.etag = etag
		self.last_modified = datetime(2026, 11, 29, tzinfo=timezone.utc)
		self.size = len(data)


class FakeDownload:
	def __init__(self, data, props):
		self._data = data
		self.properties = props

	def readall(self):
		return self._data


class FakeBlobClient:
	def __init__(self, store, container, name):
		self.store, self.container, self.name = store, container, name

	@property
	def key(self):
		return (self.container, self.name)

	def exists(self):
		return self.key in self.store.blobs

	def get_blob_properties(self):
		if not self.exists():
			raise KeyError(self.key)
		data, etag = self.store.blobs[self.key]
		return FakeProps(data, etag)

	def download_blob(self):
		data, etag = self.store.blobs[self.key]
		return FakeDownload(data, FakeProps(data, etag))

	def upload_blob(self, data, overwrite=False, content_settings=None):
		if isinstance(data, str):
			data = data.encode()
		self.store.uploads += 1
		etag = f'"v{self.store.uploads}"'
		self.store.blobs[self.key] = (data, etag)


class FakeContainerClient:
	def __init__(self, store, name):
		self.store, self.name = store, name

	def exists(self):
		return self.name in self.store.containers

	def create_container(self):
		self.store.containers.add(self.name)

	def get_blob_client(self, name):
		return FakeBlobClient(self.store, self.name, name)


class FakeBlobServiceClient:
	def __init__(self, store):
		self.store = store

	def get_blob_client(self, container, name):
		return FakeBlobClient(self.store, container, name)

	def get_container_client(self, name):
		return FakeContainerClient(self.store, name)


class FakeStore:
	def __init__(self):
		self.blobs = {}
		self.containers = {"datasets", "cache"}
		self.uploads = 0

	def put_source(self, data):
		self.uploads += 1
		self.blobs[("datasets", "All_Diets.csv")] = (data, f'"src{self.uploads}"')
