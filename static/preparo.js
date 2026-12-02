/* Worker de preparo das fotos: decodifica, reduz e comprime fora da tela principal.
   Vários destes rodam em paralelo (um por núcleo), que é o que acelera um lote de 40-50 fotos:
   quase todo o tempo de preparo é a compressão em JPEG. */
'use strict';

function reduzida(bmp, lado) {
  const escala = Math.min(1, lado / Math.max(bmp.width, bmp.height));
  const c = new OffscreenCanvas(Math.max(1, Math.round(bmp.width * escala)), Math.max(1, Math.round(bmp.height * escala)));
  c.getContext('2d').drawImage(bmp, 0, 0, c.width, c.height);
  return c;
}

self.onmessage = async e => {
  const { id, arquivo, maxPx, ladoPrevia } = e.data;
  let bmp;
  try {
    bmp = await createImageBitmap(arquivo, { imageOrientation: 'from-image' });
  } catch (err) {
    self.postMessage({ id }); // HEIC etc.: a tela envia o original, sem miniatura
    return;
  }
  try {
    const previa = reduzida(bmp, ladoPrevia).transferToImageBitmap();
    const maior = Math.max(bmp.width, bmp.height);
    const jaPequena = !maxPx || (maior <= maxPx && arquivo.type === 'image/jpeg' && arquivo.size < 3 * 1024 * 1024);
    let blob = null;
    if (!jaPequena) {
      blob = await reduzida(bmp, maxPx).convertToBlob({ type: 'image/jpeg', quality: 0.85 });
      if (blob.size >= arquivo.size) blob = null;
    }
    self.postMessage({ id, blob, previa }, [previa]);
  } catch (err) {
    self.postMessage({ id });
  } finally {
    bmp.close();
  }
};
