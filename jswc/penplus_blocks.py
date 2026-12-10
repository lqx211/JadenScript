"""The names Pen+ blocks go by in JadenScript.

``EXTENSION_BLOCKS["penP"]`` is *what the extension calls its blocks*
(``drawSolidTri``, ``setNumberInShader``, ``turnAdvancedSettingOff``); this is
what a project *writes*. The extension names its blocks by what they do to the
implementation -- a solid triangle, a number in a shader, a setting turned off
-- and a renderer written in JadenScript says what it is drawing instead:

    PenPlus.tri(0, 0, 100, 0, 50, 80)
    PenPlus.triTextured(0, 0, 100, 0, 50, 80, "grass")
    PenPlus.uniformVec3("uLight", "lit", 0.2, 0.4, 1)
    PenPlus.targetUse("scene")
    PenPlus.cull("back")

Four rules, applied to all 86 blocks:

* **A vertex is a comma.** ``drawSolidTri`` takes six numbers; ``tri`` takes
  six numbers. Nothing is grouped into a point or a list that the block does
  not itself take.
* **The noun is the thing drawn, the verb is what you do to it.** Drawing is
  ``dot`` / ``line`` / ``tri`` / ``tris`` / ``square`` / ``stamp``; the state
  those draws read is ``triTint`` / ``triSet`` / ``squareSet``. So
  ``PenPlus.triTint(c)` colours the next triangle and ``PenPlus.tri(...)``
  draws one.
* **One family, one prefix.** ``uniform*`` is everything a shader holds
  (``uniform``, ``uniformVec2``, ``uniformMatrix``, ``uniformGet``,
  ``uniformArrayVec3``); ``attribute*`` is everything per-vertex;
  ``image*`` is the Pen+ image library; ``cubemap*``, ``target*``,
  ``costume*`` likewise. A name that does not say its family is a name you
  have to look up.
* **``Get`` reads, nothing else does.** Every reporter ends in ``Get`` except
  the two that are plain nouns because they *are* the thing: ``version``,
  ``trisDrawn``, ``layerUri``, ``targets``, ``shaders``.

The call order is always the block's own order, so ``PenPlus.uniform(item, name,
shader, value)`` is ``set item (item) of (name) in (shader) to (value)`` and not
a re-arrangement of it. ``tests/test_penplus.py`` checks that every block of the
extension has a name here and that every name resolves back to its opcode.
"""

from __future__ import annotations

#: The extension's id, which is also the opcode prefix (``penP_drawSolidTri``)
#: and the key `EXTENSION_URLS` loads it by.
PENPLUS_EXTENSION = "penP"

#: opcode -> the name a project writes. The argument list is the block's own,
#: so it is not repeated here; `jswc.extensions` reads it from the catalogue.
PENPLUS_NAMES: dict[str, str] = {
    # -- drawing ------------------------------------------------------------
    "drawDot": "dot",
    "drawLine": "line",
    "drawSolidTri": "tri",
    "drawTexTri": "triTextured",
    "drawShaderTri": "triShader",
    "drawShaderSquare": "squareShader",
    "stampSprite": "stampSprite",
    # -- the pen square: state, then the two ways to stamp it ---------------
    "squareDown": "stampSquare",
    "squareTexDown": "stampSquareTextured",
    "tintSquare": "squareTint",
    "setStampAttribute": "squareSet",
    "getStampAttribute": "squareGet",
    "resetSquareAttributes": "squareReset",
    # -- the triangle: state ------------------------------------------------
    "tintTri": "triTint",
    "tintTriPoint": "triTintPoint",
    "setTrianglePointAttribute": "triPointSet",
    "getTrianglePointAttribute": "triPointGet",
    "setWholeTrianglePointAttribute": "triSet",
    "resetWholeTriangleAttributes": "triReset",
    # -- colour -------------------------------------------------------------
    "RGB2HEX": "rgbToHex",
    "HSV2RGB": "hsvToRgb",
    "getPenHSV": "penHsv",
    "isPenDown": "isPenDown",
    # -- the Pen+ image library --------------------------------------------
    "addBlankIMG": "imageBlank",
    "addIMGfromDURI": "imageAdd",
    "removeIMGfromDURI": "imageRemove",
    "doesIMGexist": "imageExists",
    "setDURIclampmode": "imageWrap",
    # -- costumes, as the library and the pen layer see them ----------------
    "getCostumeDataURI": "costumeUri",
    "getPenPlusCostumeURI": "libraryUri",
    "getDimensionOf": "costumeSize",
    "setpixelcolor": "costumePixelSet",
    "getpixelcolor": "costumePixelGet",
    # -- shaders: uniforms --------------------------------------------------
    "getAllShaders": "shaders",
    "setNumberInShader": "uniform",
    "setVec2InShader": "uniformVec2",
    "setVec3InShader": "uniformVec3",
    "setVec4InShader": "uniformVec4",
    "setTextureInShader": "uniformTexture",
    "setMatrixInShader": "uniformMatrix",
    "setMatrixInShaderArray": "uniformMatrixArray",
    "setCubeInShader": "uniformCubemap",
    "getNumberInShader": "uniformGet",
    "getVec2InShader": "uniformVec2Get",
    "getVec3InShader": "uniformVec3Get",
    "getVec4InShader": "uniformVec4Get",
    "getMatrixInShader": "uniformMatrixGet",
    "getTextureInShader": "uniformTextureGet",
    "getCubemapInShader": "uniformCubemapGet",
    # -- shaders: uniform arrays, one item at a time ------------------------
    "setArrayNumberInShader": "uniformArray",
    "setArrayVec2InShader": "uniformArrayVec2",
    "setArrayVec3InShader": "uniformArrayVec3",
    "setArrayVec4InShader": "uniformArrayVec4",
    "getArrayNumberInShader": "uniformArrayGet",
    "getArrayVec2InShader": "uniformArrayVec2Get",
    "getArrayVec3InShader": "uniformArrayVec3Get",
    "getArrayVec4InShader": "uniformArrayVec4Get",
    # -- shaders: one attribute of one vertex -------------------------------
    "setNumberAttributeInShader": "attribute",
    "setVec2AttributeInShader": "attributeVec2",
    "setVec3AttributeInShader": "attributeVec3",
    "setVec4AttributeInShader": "attributeVec4",
    # -- cubemaps -----------------------------------------------------------
    "createCubemap": "cubemap",
    "doesCubemapexist": "cubemapExists",
    "removeCubemapfromDURI": "cubemapRemove",
    # -- many triangles, from a list ---------------------------------------
    "renderSolidTrisFromList": "tris",
    "renderTexturedTrisFromList": "trisTextured",
    "renderShaderTrisFromList": "trisShader",
    "solidTriDef": "triDef",
    "texTriDef": "triDefTextured",
    "editTriDef": "triDefEdit",
    # -- render targets -----------------------------------------------------
    "createRenderTexture": "target",
    "createRenderTextureOfSize": "targetOfSize",
    "removeRenderTexture": "targetRemove",
    "doesRenderTextureExist": "targetExists",
    "getRenderTextures": "targets",
    "targetRenderTexture": "targetUse",
    "clearRenderTexture": "targetClear",
    # -- the renderer's own switches ---------------------------------------
    "getPenPVersion": "version",
    "getTrianglesDrawn": "trisDrawn",
    "getPenRenderLayer": "layerUri",
    "setCullMode": "cull",
    "setTriangleFilterMode": "filter",
    "turnAdvancedSettingOff": "setting",
    "clearDepth": "clearDepth",
    "setAdvancedOptionValueTo": "option",
    "setPrefix": "prefix",
}


# ---------------------------------------------------------------------------
# the dropdowns
# ---------------------------------------------------------------------------

#: menu -> {the word a project writes: the value the extension stores}.
#:
#: Half of Pen+ `s dropdowns are codepoints, not names -- ``stampSquare`` is
#: "0" for width and "11" for depth, ``filterType`` is a WebGL constant, and a
#: project that writes ``squareSet("rotation", 45)`` has to know that rotation
#: is "2". Naming them here means the source says what it means and the block
#: still gets the number the extension reads.
#:
#: A menu that is *not* in this table holds names of the project's own things
#: (a sprite, a costume, a shader, a list) and is passed through untouched.
PENPLUS_MENUS: dict[str, dict[str, str]] = {
    "stampSquare": {
        "width": "0", "height": "1", "rotation": "2",
        "u multiplier": "3", "u offset": "4",
        "v multiplier": "5", "v offset": "6",
        "red": "7", "green": "8", "blue": "9",
        "opacity": "10", "alpha": "10",
        "depth": "11",
    },
    "triAttribute": {
        "u value": "0", "v value": "1",
        "red": "2", "green": "3", "blue": "4",
        "depth": "5", "depth value": "5",
        "corner pinch": "6",
        "opacity": "7", "alpha": "7",
    },
    "wholeTriAttribute": {
        "red": "2", "green": "3", "blue": "4",
        "depth": "5", "depth value": "5",
        "opacity": "7", "alpha": "7",
    },
    "pointMenu": {"a": "1", "b": "2", "c": "3"},
    "vec2Component": {"x": "0", "y": "1"},
    "vec3Component": {"x": "0", "y": "1", "z": "2"},
    "vec4Component": {"x": "0", "y": "1", "z": "2", "w": "3"},
    "filterType": {"closest": "9728", "nearest": "9728", "linear": "9729"},
    "wrapType": {
        "clamp": "33071", "repeat": "10497",
        "mirrored": "33648", "mirror": "33648",
    },
    "cullMode": {
        "neither way": "0", "none": "0",
        "clock-wise": "1028", "clockwise": "1028", "cw": "1028",
        "counter clock-wise": "1029", "counter-clockwise": "1029", "ccw": "1029",
    },
    "prefixTypes": {
        "pen+ costumes": "penPlusTextures", "costumes": "penPlusTextures",
        "render textures": "renderTextures", "targets": "renderTextures",
    },
}


def _menu_key(word: object) -> str:
    return " ".join(str(word).strip().lower().replace("_", " ").split())


def menu_value(menu: str, word: object) -> str:
    """The dropdown value for a written `word`, or the word itself.

    A literal the table does not know is left alone: it may be a codepoint the
    caller meant (``squareSet("2", 45)``), or a name from the project
    (``triTextured(..., "grass")``), and neither is an error.
    """
    table = PENPLUS_MENUS.get(menu)
    text = str(word)
    if not table:
        return text
    key = _menu_key(word)
    if key in table:
        return table[key]
    # "U-Multiplier", "uMultiplier" and "U multiplier" are one word.
    squashed = key.replace(" ", "").replace("-", "")
    for name, value in table.items():
        if name.replace(" ", "") == squashed:
            return value
    return text


def menu_word(menu: str, value: object) -> str | None:
    """The word a stored dropdown `value` was written as, or None.

    The first spelling of a value wins, so the shorter alias of a pair
    (``alpha``/``opacity``) is the one the decompiler writes back.
    """
    table = PENPLUS_MENUS.get(menu)
    if not table:
        return None
    text = str(value)
    for name, stored in table.items():
        if stored == text:
            return name
    return None
