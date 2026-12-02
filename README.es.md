# PdfPiston

[English](README.md) | **Español**

<a href="https://ko-fi.com/guillermovidal"><img src="https://storage.ko-fi.com/cdn/kofi3.png" alt="Invítame a un café en Ko-fi" height="40"></a>

![La ventana de PdfPiston en Windows](Screenshot.png)

Un compresor de PDF con una interfaz de usuario que mis compañeros definieron como «soviética».

Lleva al límite lo técnicamente posible en la compresión de PDF, usando todos los trucos disponibles para que tu PDF quede
lo más pequeño posible.

En las pruebas que hice frente a otros compresores de PDF logró alrededor de un **30 % más de compresión**:

| | Tamaño |
|---|---|
| PDF original | 120 MB |
| Otros compresores | 30 MB |
| **PdfPiston** | **20 MB** |

La animación del pistón aporta un 0,1 % extra 😏

Si descubro más trucos de compresión, los iré añadiendo. De momento, diría que el resultado es bastante impresionante.

¿Te gusta PdfPiston? [Invítame a un café](https://ko-fi.com/guillermovidal), ¡gracias!

## Cómo funciona
Suelta un PDF en la ventana (o sobre el icono del .exe) y obtendrás `nombre.pistoned.pdf` a su lado: las mismas páginas,
ocupando mucho menos. El original nunca se modifica.

Fusiona los flujos idénticos byte a byte, adelgaza las fuentes incrustadas, convierte el texto repetido entre páginas en bloques
compartidos, recodifica sin pérdidas las máscaras de 1 bit (CCITT G4), reduce las imágenes a su tamaño impreso (este paso tiene
pérdidas, y cada imagen debe superar un control de calidad y color) y termina con un compresor deflate más potente. Los detalles
están en la cabecera de `squeeze.py`.

## Uso
* **Windows:** descomprime `PdfPiston-windows.zip` donde quieras (sirve una memoria USB) y ejecuta `PdfPiston.exe`. No se instala
  nada. Suelta los PDF en la ventana o sobre el icono del `.exe`. Si son varios, se ponen en cola. Pulsa **D** para ver los
  detalles técnicos.
* **Desde el código fuente (cualquier sistema):** `pip install -r requirements.txt` y después `python pdfpiston.py [archivos]`
  (ventana) o `python squeeze.py entrada.pdf salida.pdf` (terminal, con una barra de progreso de pistón; sin argumentos muestra
  todos los valores por defecto).

## Instalación
`PdfPiston-Setup.exe` instala para el usuario actual o, si lo ejecuta un administrador, para todos los usuarios. Instalación
silenciosa: `/S /CurrentUser` o `/S /AllUsers`. El zip no necesita instalación.

## Compilar la aplicación para Windows
* En un PC con Windows y Python 3.12 o superior: `build_windows.bat` (añade `onefile` para obtener un único .exe, que tarda más
  en abrirse).
* Sin PC con Windows: sube esta carpeta a GitHub y ejecuta el flujo *build-windows* (pestaña Actions).

## Notas
* La **compresión extra** (el último paso, *Extra squeeze*) usa el compresor de 7-Zip (la versión de Windows incluye `7za.exe`;
  desde el código fuente, cualquier `7z` del PATH) y, si no lo encuentra, `zopfli` (más lento y alrededor de un 1 % menos eficaz).
  Desmarca la casilla en la ventana para saltarte este paso.
* La compilación para Windows añade `7za.exe` y una carpeta `licenses` (`bundle_extras.py`). Conserva esa carpeta cuando
  compartas la aplicación. 7-Zip tiene licencia GNU LGPL, https://www.7-zip.org
* Autocomprobación: `python squeeze.py --selftest`.
* La herramienta de terminal es `squeeze.py`.

## Licencia
PdfPiston es software libre bajo la [Licencia Pública General de GNU v3.0](LICENSE). Los componentes de terceros incluidos
conservan sus propias licencias.
