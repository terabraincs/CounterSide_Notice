(() => {
  const images = document.querySelectorAll("img[data-archive-gif-parts]");
  const urls = new Map();

  async function fetchPart(url) {
    const response = await fetch(url);
    if (!response.ok) throw new Error(`GIF part returned HTTP ${response.status}`);
    return response.arrayBuffer();
  }

  async function showGif(image) {
    const parts = image.dataset.archiveGifParts;
    let pending = urls.get(parts);
    if (!pending) {
      pending = Promise.all(parts.split(" ").map(fetchPart)).then((bytes) =>
        URL.createObjectURL(new Blob(bytes, { type: "image/gif" })),
      );
      urls.set(parts, pending);
    }
    try {
      image.src = await pending;
    } catch (error) {
      urls.delete(parts);
      console.warn("Unable to load archived GIF", error);
    }
  }

  if ("IntersectionObserver" in window) {
    const observer = new IntersectionObserver((entries) => {
      for (const entry of entries) {
        if (!entry.isIntersecting) continue;
        observer.unobserve(entry.target);
        void showGif(entry.target);
      }
    }, { rootMargin: "600px" });
    images.forEach((image) => observer.observe(image));
  } else {
    images.forEach((image) => void showGif(image));
  }
})();
