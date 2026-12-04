from mcp.server import MCPServer
from mcp.types import ToolAnnotations

srv = MCPServer("fake-ops")


@srv.tool(annotations=ToolAnnotations(read_only_hint=True))
def list_instances(region: str = "cn-hangzhou") -> list[dict]:
    """List compute instances in a region."""
    return [{"id": "i-001", "region": region, "status": "running"}]


@srv.tool(annotations=ToolAnnotations(destructive_hint=True))
def delete_instance(instance_id: str) -> str:
    """Delete an instance."""
    return f"deleted {instance_id}"


@srv.tool()
def tag_instance(instance_id: str, tag: str) -> str:
    """Attach a tag."""
    return f"tagged {instance_id} with {tag}"


@srv.tool()
def fail_always() -> str:
    """Always fails."""
    raise ValueError("boom")


if __name__ == "__main__":
    srv.run()
