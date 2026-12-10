# Pen+ — triangles, shaders and render targets on the pen layer

Pen+ (`penP`, by ObviousAlexC) is a TurboWarp extension that turns the pen
layer into a small GPU renderer: the pen can draw a triangle with three
colours, a triangle with a texture, or a triangle through a GLSL shader, into
the pen layer itself or into an off-screen *render target* that can be used as
a texture later.

```
https://extensions.turbowarp.org/obviousAlexC/penPlus.js
```

JadenScript knows all **86 blocks** of it. `PenPlus.<name>(…)` is the spelling,
and it is also what the decompiler writes back, so a project imported from
Scratch (`penP_drawSolidTri`) round-trips through source and back to the same
block.

**TurboWarp only.** A `--target scratch` build that uses `PenPlus` fails with
[`E0091`](./CLI.md) instead of writing a project whose 86 blocks would never
resolve — Scratch cannot load a custom extension at all. Put the triangles
behind `#if TW` if one source has to produce both.

## The names

The extension names its blocks after what they do to the implementation
(`drawSolidTri`, `setNumberInShader`, `turnAdvancedSettingOff`). A renderer
written in JadenScript says what it is *drawing*, so:

* **a vertex is a comma** — `tri` takes six numbers because the block takes six
  numbers; nothing is grouped into a point or a list the block does not take;
* **the noun is the thing, the verb is what you do to it** — drawing is `dot`,
  `line`, `tri`, `tris`, `stamp*`; the state those draws read is `triTint`,
  `triSet`, `squareSet`;
* **one family, one prefix** — `uniform*` is everything a shader holds,
  `attribute*` everything per-vertex, `image*` the Pen+ image library,
  `cubemap*`, `target*`, `costume*` likewise;
* **`Get` reads and nothing else does** — except the five that are plain nouns
  because they *are* the thing: `version`, `trisDrawn`, `layerUri`, `targets`,
  `shaders`.

The call order is always the block's own order.

## Drawing

| call | the block |
| --- | --- |
| `PenPlus.dot(x, y)` | draw dot at `x` `y` |
| `PenPlus.line(x1, y1, x2, y2)` | draw line from `x1 y1` to `x2 y2` |
| `PenPlus.tri(x1, y1, x2, y2, x3, y3)` | draw triangle between the three points |
| `PenPlus.triTextured(x1, y1, x2, y2, x3, y3, texture)` | … with a costume as its texture |
| `PenPlus.triShader(shader, x1, y1, x2, y2, x3, y3)` | … through a shader |
| `PenPlus.squareShader(shader)` | draw the pen square through a shader |
| `PenPlus.stampSprite(sprite)` | stamp another sprite |
| `PenPlus.stampSquare()` | stamp the pen square |
| `PenPlus.stampSquareTextured(texture)` | … with a costume as its texture |

The pen square is Pen+’s textured quad: its corners, size, rotation, UVs and
tint are *state*, set before stamping it.

| call | the block |
| --- | --- |
| `PenPlus.squareSet(target, number)` | set the pen square's `target` (see the menu words below) |
| `PenPlus.squareGet(target)` → value | read one of them back |
| `PenPlus.squareTint(color)` | tint it |
| `PenPlus.squareReset()` | back to the defaults |

The single triangle is state too:

| call | the block |
| --- | --- |
| `PenPlus.triTint(color)` | tint the next triangle |
| `PenPlus.triTintPoint(point, color)` | tint one of its corners (`"a"`, `"b"`, `"c"`) |
| `PenPlus.triPointSet(point, attribute, value)` | set one corner's attribute |
| `PenPlus.triPointGet(point, attribute)` → value | read it |
| `PenPlus.triSet(attribute, value)` | set the attribute on all three corners |
| `PenPlus.triReset()` | back to the defaults |

## Colour and the pen itself

| call | the block |
| --- | --- |
| `PenPlus.rgbToHex(r, g, b)` → value | three 0–255 channels as `#rrggbb`, which is what a colour slot wants |
| `PenPlus.hsvToRgb(h, s, v)` → value | the other way round |
| `PenPlus.penHsv(component)` → value | one of the pen's `color`, `saturation`, `brightness`, `transparency`, `hex code`, `size` |
| `PenPlus.isPenDown()` → yes/no | is the pen down |

## Many triangles at once

A black-MIDI-shaped scene cannot afford one block per triangle, so Pen+ reads a
list of triangle *definitions*, each one a row of numbers:

| call | the block |
| --- | --- |
| `PenPlus.triDef(x1, y1, c1, x2, y2, c2, x3, y3, c3)` → value | one solid triangle, as a string |
| `PenPlus.triDefTextured(x1, y1, c1, …, u3, v3)` → value | … with the three UVs |
| `PenPlus.triDefEdit(attribute, point, value, def)` → value | change one corner of one definition |
| `PenPlus.tris(list)` | draw every solid definition in the list |
| `PenPlus.trisTextured(list, texture)` | … as textured triangles |
| `PenPlus.trisShader(list, shader)` | … through a shader |

```jsw
public void frame() {
    Rows.items.clear();
    _i = 1;
    repeat (n) {
        Rows.items.add(PenPlus.triDef(x1, y1, "#ff8800", x2, y2, "#ffcc44", x3, y3, "#883300"));
        _i += 1;
    }
    PenPlus.tris(Rows.items);
}
```

## Shaders

`shaders` names the shader (its name from the extension's own shader editor);
`uniformName` is the GLSL uniform. Every setter takes the value, and the getters
take the component they read.

| call | the block |
| --- | --- |
| `PenPlus.shaders()` | list the project's shaders |
| `PenPlus.uniform(uniform, shader, value)` | a float |
| `PenPlus.uniformVec2(uniform, shader, x, y)` | a `vec2` |
| `PenPlus.uniformVec3(uniform, shader, x, y, z)` | a `vec3` |
| `PenPlus.uniformVec4(uniform, shader, x, y, z, w)` | a `vec4` |
| `PenPlus.uniformTexture(uniform, shader, texture)` | a `sampler2D` from a costume |
| `PenPlus.uniformCubemap(uniform, shader, cubemap)` | a `samplerCube` |
| `PenPlus.uniformMatrix(uniform, shader, list)` | a `mat4` from a list of 16 |
| `PenPlus.uniformMatrixArray(uniform, shader, array)` | … as the extension’s own array form |
| `PenPlus.uniformGet(uniform, shader)` → value | read a float |
| `PenPlus.uniformVec2Get(component, uniform, shader)` → value | `"x"` or `"y"` |
| `PenPlus.uniformVec3Get(component, uniform, shader)` → value | `"x"`, `"y"`, `"z"` |
| `PenPlus.uniformVec4Get(component, uniform, shader)` → value | `"x"`, `"y"`, `"z"`, `"w"` |
| `PenPlus.uniformTextureGet(uniform, shader)` → value | what texture is bound |
| `PenPlus.uniformCubemapGet(uniform, shader)` → value | what cubemap is bound |
| `PenPlus.uniformMatrixGet(uniform, shader)` → value | the matrix, as an array |

Uniform *arrays* are set one item at a time, and every item is addressed by its
index first:

| call | the block |
| --- | --- |
| `PenPlus.uniformArray(item, uniform, shader, value)` | `arr[i]` = value |
| `PenPlus.uniformArrayVec2(item, uniform, shader, x, y)` | `arr[i]` = vec2 |
| `PenPlus.uniformArrayVec3(item, uniform, shader, x, y, z)` | `arr[i]` = vec3 |
| `PenPlus.uniformArrayVec4(item, uniform, shader, x, y, z, w)` | `arr[i]` = vec4 |
| `PenPlus.uniformArrayGet(item, uniform, shader)` → value | read it back |
| `PenPlus.uniformArrayVec2Get(item, component, uniform, shader)` → value | one component |
| `PenPlus.uniformArrayVec3Get(item, component, uniform, shader)` → value | one component |
| `PenPlus.uniformArrayVec4Get(item, component, uniform, shader)` → value | one component |

Per-vertex attributes are named by *your* GLSL:

| call | the block |
| --- | --- |
| `PenPlus.attribute(name, point, shader, value)` | a float attribute of one corner |
| `PenPlus.attributeVec2(name, point, shader, x, y)` | a `vec2` attribute |
| `PenPlus.attributeVec3(name, point, shader, x, y, z)` | a `vec3` attribute |
| `PenPlus.attributeVec4(name, point, shader, x, y, z, w)` | a `vec4` attribute |

## Render targets, cubemaps and the image library

| call | the block |
| --- | --- |
| `PenPlus.target(name)` | a render target the size of the stage |
| `PenPlus.targetOfSize(name, width, height)` | … of a size you choose |
| `PenPlus.targetUse(name)` | draw the triangles *into* it; `"Scratch Stage"` goes back to the pen layer |
| `PenPlus.targetClear(name)` | clear it |
| `PenPlus.targetExists(name)` → yes/no | is there one by that name |
| `PenPlus.targets()` → value | every render target |
| `PenPlus.targetRemove(name)` | delete it |
| `PenPlus.cubemap(name, left, right, back, front, bottom, top)` | six costumes as a cubemap |
| `PenPlus.cubemapExists(name)` → yes/no | |
| `PenPlus.cubemapRemove(name)` | |
| `PenPlus.imageBlank(color, width, height, name)` | a blank image in the Pen+ library |
| `PenPlus.imageAdd(dataURI, name)` | an image from a data URI |
| `PenPlus.imageRemove(name)` | |
| `PenPlus.imageExists(name)` → yes/no | |
| `PenPlus.imageWrap(mode)` | how an imported image wraps (`clamp`, `repeat`, `mirrored`) |
| `PenPlus.costumeUri(costume)` → value | a costume as a data URI |
| `PenPlus.libraryUri(costume)` → value | a *library* costume as a data URI |
| `PenPlus.costumeSize(dimension, costume)` → value | `"width"` or `"height"` |
| `PenPlus.costumePixelSet(x, y, color, costume)` | write a pixel of an image |
| `PenPlus.costumePixelGet(x, y, costume)` → value | read one |

## The renderer’s own switches

| call | the block |
| --- | --- |
| `PenPlus.version()` → value | the Pen+ version |
| `PenPlus.trisDrawn()` → value | triangles drawn this frame |
| `PenPlus.layerUri()` → value | the pen layer as a PNG data URI |
| `PenPlus.cull(direction)` | hide triangles that face `neither way` / `clock-wise` / `counter clock-wise` |
| `PenPlus.filter(mode)` | texture filtering: `closest` or `linear` |
| `PenPlus.clearDepth()` | erase the depth buffer |
| `PenPlus.setting(name, on)` | `allow 'Corner Pinch < 1'` or `clamp depth value` |
| `PenPlus.option(name, value)` | `maximum depth value` |
| `PenPlus.prefix(kind, value)` | the texture-name prefix for `Pen+ Costumes` / `Render Textures` |

## Dropdowns: words, not codepoints

Half of Pen+’s dropdowns store numbers — `stampSquare` is `"0"` for width and
`"11"` for depth, `filterType` is a WebGL constant. The compiler translates a
literal word into the value the extension compares against, and the decompiler
writes the word back, so the source reads and the block works:

| menu | words |
| --- | --- |
| pen square target | `width`, `height`, `rotation`, `u multiplier`, `u offset`, `v multiplier`, `v offset`, `red`, `green`, `blue`, `opacity`, `depth` |
| triangle corner (point) | `a`, `b`, `c` (the block’s own `1`, `2`, `3` also work) |
| triangle point attribute | `u value`, `v value`, `red`, `green`, `blue`, `depth`, `corner pinch`, `opacity` |
| whole triangle attribute | `red`, `green`, `blue`, `depth`, `opacity` |
| vector component | `x`, `y`, `z`, `w` |
| texture filter | `closest`, `linear` |
| wrap | `clamp`, `repeat`, `mirrored` |
| cull | `neither way`, `clock-wise`, `counter clock-wise` (`cw`, `ccw`) |

A literal the table does not know is left alone, because most menus hold names
from the project — a sprite, a costume, a shader, a render target, a list:

```jsw
PenPlus.triTextured(0, 0, 100, 0, 50, 80, "grass");   // a costume
PenPlus.targetUse("scene");                            // a render target
PenPlus.squareSet("rotation", 45);                     // a codepoint menu, by word
PenPlus.squareSet("2", 45);                            // … or by its value
```

## Three things that are easy to get wrong

* **`PenPlus.filter` is the texture filter, not the note player’s `Player.filter`.**
  They are different namespaces and different ideas.
* **The triangle and the square are state.** `triTint` colours the *next*
  triangle; `tri(…)` draws one. Interleaving two objects means setting the
  attributes again — there is no per-triangle colour argument on `tri`.
* **Depth is written by the shader, not by the pen.** `PenPlus.clearDepth()`
  once a frame is what keeps a 3D scene from accumulating z-values, and
  `PenPlus.setting("clamp depth value", "on")` is what keeps a triangle past the
  far plane from wrapping through the camera.

## A textured quad, start to finish

```jsw
public void greenFlag() {
    PenPlus.target("scene");
    PenPlus.targetUse("scene");
    PenPlus.clearDepth();
    PenPlus.squareSet("width", 240);
    PenPlus.squareSet("height", 135);
    PenPlus.squareSet("rotation", 0);
    PenPlus.stampSquareTextured("grass");
    PenPlus.targetUse("Scratch Stage");  // the extension's own "back to the pen"
}
```

Everything under `PenPlus.*` is one opcode each; the extension's own spelling
(`PenPlus.drawSolidTri`, `PenPlus.setNumberInShader`) resolves too, which is
what makes an imported project readable before it is re-spelled.
