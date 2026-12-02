"""The one gateway to OPC UA. This is the ONLY package module that imports asyncua.

The gateway class keeps the asyncua client in a private attribute and exposes
five methods: connect, close, namespace_array, browse, read. It sends only the
Browse and Read services (plus the session setup that connect needs).
"""

import base64
import enum
import uuid

from asyncua import Client, ua  # pip install asyncua==1.1.8

from .allowlist import NodeRef

# Attribute names a caller may ask for, plus Value for read_values.
ATTRIBUTES = {
    "Value": ua.AttributeIds.Value,
    "DisplayName": ua.AttributeIds.DisplayName,
    "Description": ua.AttributeIds.Description,
    "NodeClass": ua.AttributeIds.NodeClass,
    "DataType": ua.AttributeIds.DataType,
    "ValueRank": ua.AttributeIds.ValueRank,
    "ArrayDimensions": ua.AttributeIds.ArrayDimensions,
    "AccessLevel": ua.AttributeIds.AccessLevel,
    "UserAccessLevel": ua.AttributeIds.UserAccessLevel,
    "MinimumSamplingInterval": ua.AttributeIds.MinimumSamplingInterval,
}
HIERARCHICAL_REFERENCES = ua.NodeId(33, 0)
NODE_CLASSES = {int(c): c.name for c in ua.NodeClass}


class UaGatewayError(Exception):
    """An OPC UA or connection error, with asyncua types removed."""


def _to_node_id(ref):
    if ref.idtype == "i":
        return ua.NodeId(int(ref.ident), ref.ns, ua.NodeIdType.Numeric)
    if ref.idtype == "g":
        return ua.NodeId(uuid.UUID(ref.ident), ref.ns, ua.NodeIdType.Guid)
    if ref.idtype == "b":
        return ua.NodeId(base64.b64decode(ref.ident), ref.ns, ua.NodeIdType.ByteString)
    return ua.NodeId(ref.ident, ref.ns, ua.NodeIdType.String)


def _from_node_id(node_id):
    """Return a NodeRef, or None for a remote (other server or URI) node ID."""
    if isinstance(node_id, ua.ExpandedNodeId) and (node_id.NamespaceUri or node_id.ServerIndex):
        return None
    kind = node_id.NodeIdType
    if kind == ua.NodeIdType.String:
        return NodeRef(node_id.NamespaceIndex, "s", node_id.Identifier)
    if kind == ua.NodeIdType.Guid:
        return NodeRef(node_id.NamespaceIndex, "g", str(node_id.Identifier))
    if kind == ua.NodeIdType.ByteString:
        return NodeRef(node_id.NamespaceIndex, "b", base64.b64encode(node_id.Identifier).decode("ascii"))
    return NodeRef(node_id.NamespaceIndex, "i", str(node_id.Identifier))


def _plain(value):
    """Turn asyncua types into plain Python types. Unknown structures pass through."""
    if isinstance(value, list):
        return [_plain(v) for v in value]
    if isinstance(value, ua.LocalizedText):
        return value.Text
    if isinstance(value, ua.QualifiedName):
        return f"{value.NamespaceIndex}:{value.Name}"
    if isinstance(value, ua.NodeId):
        return value.to_string()
    if isinstance(value, ua.StatusCode):
        return value.name
    if isinstance(value, enum.Enum):
        return value.name
    if isinstance(value, uuid.UUID):
        return str(value)
    if isinstance(value, ua.ServerStatusDataType):
        return {"State": _plain(value.State), "StartTime": value.StartTime, "CurrentTime": value.CurrentTime}
    return value


class UaGateway:
    """Read-only access to one OPC UA endpoint."""

    def __init__(self, endpoint, security=None, timeout_s=5):
        self._endpoint = endpoint
        self._security = security
        self._client = Client(endpoint, timeout=timeout_s)
        self._connected = False

    async def connect(self):
        if self._connected:
            return
        try:
            if self._security:
                await self._client.set_security_string(self._security)
            await self._client.connect()
        except TimeoutError:
            raise
        except (ua.UaError, OSError, ValueError) as exc:
            raise UaGatewayError(f"connect failed: {type(exc).__name__}: {exc}") from None
        self._connected = True

    async def close(self):
        if self._connected:
            self._connected = False
            try:
                await self._client.disconnect()
            except (ua.UaError, OSError):
                pass

    async def namespace_array(self):
        try:
            return list(await self._client.get_namespace_array())
        except TimeoutError:
            raise
        except (ua.UaError, OSError) as exc:
            raise UaGatewayError(f"{type(exc).__name__}: {exc}") from None

    async def browse(self, ref):
        """Browse forward hierarchical references. Return (status, children)."""
        desc = ua.BrowseDescription()
        desc.NodeId = _to_node_id(ref)
        desc.BrowseDirection = ua.BrowseDirection.Forward
        desc.ReferenceTypeId = HIERARCHICAL_REFERENCES
        desc.IncludeSubtypes = True
        desc.NodeClassMask = 0
        desc.ResultMask = ua.BrowseResultMask.All
        params = ua.BrowseParameters()
        params.View = ua.ViewDescription()
        params.RequestedMaxReferencesPerNode = 0
        params.NodesToBrowse = [desc]
        try:
            results = await self._client.uaclient.browse(params)
        except TimeoutError:
            raise
        except (ua.UaError, OSError) as exc:
            raise UaGatewayError(f"{type(exc).__name__}: {exc}") from None
        result = results[0]
        children = []
        for rd in result.References or []:
            children.append({
                "ref": _from_node_id(rd.NodeId),
                "browse_name": _plain(rd.BrowseName),
                "display_name": _plain(rd.DisplayName),
                "node_class": _plain(rd.NodeClass),
            })
        return result.StatusCode.name, children

    async def read(self, items):
        """One Read service call. `items` is a list of (NodeRef, attribute name)."""
        params = ua.ReadParameters()
        params.TimestampsToReturn = ua.TimestampsToReturn.Both
        for ref, attr in items:
            rv = ua.ReadValueId()
            rv.NodeId = _to_node_id(ref)
            rv.AttributeId = ATTRIBUTES[attr]
            params.NodesToRead.append(rv)
        try:
            results = await self._client.uaclient.read(params)
        except TimeoutError:
            raise
        except (ua.UaError, OSError) as exc:
            raise UaGatewayError(f"{type(exc).__name__}: {exc}") from None
        out = []
        for (ref, attr), dv in zip(items, results):
            variant = dv.Value
            value = _plain(variant.Value) if variant is not None else None
            if attr == "NodeClass" and isinstance(value, int) and value in NODE_CLASSES:
                value = NODE_CLASSES[value]
            out.append({
                "value": value,
                "data_type": variant.VariantType.name if variant is not None and variant.Value is not None else None,
                "status": dv.StatusCode.name if dv.StatusCode is not None else "Good",
                "source_timestamp": dv.SourceTimestamp,
                "server_timestamp": dv.ServerTimestamp,
            })
        return out
