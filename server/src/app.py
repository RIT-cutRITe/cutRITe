"""FastAPI entrypoint for the cutRITe API.

Proxies the Boxes.py web app and exposes its generators and their parameters as JSON.
"""

import logging
import os
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from typing import Annotated

import requests
from bs4 import BeautifulSoup
from fastapi import FastAPI, HTTPException, Query, Request, Response
from fastapi.middleware.cors import CORSMiddleware

from src.globber import glob_params, load_patterns
from src.scraper import menu_search, retrieve_description, retrieve_parameters
from src.types import Description, Generator, ParametersResponse

# Base URL of the Boxes.py service.
URL = "http://boxes:8000"


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None]:
    """Initialize the generator cache on app startup."""
    app.state.itemsDict = {}
    yield

app = FastAPI(
    title="cutRITe Boxes API",
    description="API for retrieving Boxes.py generators and parameters.",
    version="1.0.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:8080", "http://localhost:5173"],
    allow_methods=["GET", "POST"],
)

# One logger to rule them all. Modules call logging.getLogger(__name__).
logging.basicConfig(
    level=os.environ.get("LOG_LEVEL", "INFO").upper(),
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
logger = logging.getLogger(__name__)

@app.get("/")
async def root() -> dict:
    """Return a hello-world message; useful as a liveness check."""
    return {"message": "Hello, World!"}

@app.get(
    "/getAll",
    response_model=dict[str, Generator],
    tags=["Generators"],
    summary="Get all box generators",
    description="Retrieves all available generators from Boxes.py. Results are cached.",
)
async def get_all(request: Request) -> dict:
    """Scrape the Boxes.py menu page for all generators, caching them in app state."""
    if len(request.app.state.itemsDict) == 0:
        response = requests.get(URL + "/Menu", timeout=10)
        response.raise_for_status()

        soup = BeautifulSoup(response.text, "html.parser")

        request.app.state.itemsDict = menu_search(soup)
    return request.app.state.itemsDict


@app.get(
    "/getAllParams",
    response_model=ParametersResponse,
    tags=["Generators"],
    summary="Get generator parameters",
    description="Retrieves available parameters for a specified Boxes.py generator.")
async def get_all_params(request: Request,
    name: Annotated[
        str,
        Query(
            ...,
            description="The generator identifier returned by /getAll",
            examples=["ABox"]
    )],
    advanced: Annotated[bool, Query(
        description="Flag for if we are including advanced parameters in response, defaults to 'False'",
    )] = False #defaults to false when no parameter provided
    ) -> dict:
    """Scrape one generator's page and return its parameters grouped by section.
    Also includes the adavanced parameter to signal if we should include advanced parameters
    URL/getAllParams?name=<name>&advanced=<bool> where advanced defaults to False.
    Raises:
        HTTPException: 400 if ``name`` was not returned by ``/getAll``.
    """

    # Some verification that name isn't malicious
    # Fill the cache if this is the first request since startup (e.g. a direct /editing/<name> load).
    if name not in await get_all(request):
        raise HTTPException(status_code=400, detail=f"Generator {name} does not exist")

    response = requests.get(URL + "/" + name, timeout=10)
    response.raise_for_status()

    soup = BeautifulSoup(response.text, "html.parser")

    data = retrieve_parameters(soup)

    result = {
        "status": "success",
        "count": sum(len(parameters) for parameters in data.values()),
        "data": data,
    }
    if advanced:
        return result
    # Extra CPU time on every request but means we don't have a stale cache type issue. Maybe worth?
    return glob_params(result, name, load_patterns())


@app.get(
    "/getDescription",
    response_model=Description,
    tags=["Generators"],
    summary="Get generator description",
    description="Retrieves the name, description and images of a specified Boxes.py generator.")
async def get_description(request: Request,
    name: Annotated[str, Query(
        ...,
        description="The generator identifier returned by /getAll",
        examples=["ABox"]
    )]) -> dict:
    """Scrape one generator's page and return its name, description and images.

    Raises:
        HTTPException: 400 if ``name`` was not returned by ``/getAll``.
    """
    # Fill the cache if this is the first request since startup (e.g. a direct /editing/<name> load).
    if name not in await get_all(request):
        raise HTTPException(status_code=400, detail=f"Generator {name} does not exist")

    response = requests.get(URL + "/" + name, timeout=10)
    response.raise_for_status()

    return retrieve_description(BeautifulSoup(response.text, "html.parser"))


@app.get(
    "/getImage",
    # response_model=Response,
    tags=["Generators"],
    summary="Get generator image from path",
    description="Retrieves image for a specified Boxes.py image link.",
)
async def get_image(
    request: Request,
    path: Annotated[
        str, Query(..., description="The image returned by /getAll", examples=["ABox"])
    ],
) -> Response:
    """."""
    result = requests.get(URL + path)
    if result.status_code > 300:
        raise HTTPException(result.status_code, detail="Image not found: " + path)
    return Response(result.content, media_type="image/jpeg")


@app.post(
    "/generate",
    tags=["Generators"],
    summary="Get generator svg",
    description="Retrieves svg for a specified Boxes.py generator and parameters.",
)
async def generate(
    request: Request,
    name: Annotated[
        str,
        Query(..., description="The generator identifier returned by /getAll", examples=["ABox"]),
    ],
    parameters: dict[str, str | bool],
) -> Response:
    """Render the generator's SVG from a flat ``{param_name: value}`` JSON body."""
    # render=1 makes Boxes.py return the SVG instead of the settings form
    result = requests.get(f"{URL}/{name}", params={**parameters, "render": 1}, timeout=10)
    if result.status_code >= 300:
        raise HTTPException(result.status_code, detail="Generation failed: " + name)
    return Response(result.content, media_type="image/svg+xml")


@app.post(
    "/export",
    tags=["Generators"],
    summary="Export generator file",
    description="Retrieves a file in the given format for a Boxes.py generator and parameters.",
)
async def export(
    request: Request,
    name: Annotated[
        str,
        Query(..., description="The generator identifier returned by /getAll", examples=["ABox"]),
    ],
    file_format: Annotated[
        str,
        Query(..., alias="format", description="A format of the generator", examples=["dxf"]),
    ],
    parameters: dict[str, str | bool],
) -> Response:
    """Render the generator in ``file_format`` from a flat ``{param_name: value}`` JSON body."""
    result = requests.get(
        f"{URL}/{name}", params={**parameters, "format": file_format, "render": 1}, timeout=10
    )
    if result.status_code >= 300:
        raise HTTPException(result.status_code, detail="Export failed: " + name)
    return Response(result.content, media_type="application/octet-stream")
