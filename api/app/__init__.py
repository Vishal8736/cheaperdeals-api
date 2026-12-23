
import warnings as _w

# v24.75: the MCP library's settings class triggers a harmless pydantic notice on every start; hide only that one
_w.filterwarnings("ignore", message=r".*Field 'lifespan' has an incomplete definition.*")
