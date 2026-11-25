({
  // Replace with the specific page function the user wants to export.
  describe(params) {
    return { title: document.title, url: location.href, input: params };
  },
});
