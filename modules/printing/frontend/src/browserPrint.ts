/**
 * Let the browser print a page the server rendered. The page sits in a frame
 * of its own without scripts; the same origin is only there so that this
 * window may open the print dialog of the frame.
 */
export function printPage(html: string): Promise<void> {
  return new Promise((resolve, reject) => {
    const frame = document.createElement("iframe");
    frame.setAttribute("sandbox", "allow-same-origin allow-modals");
    frame.setAttribute("aria-hidden", "true");
    frame.tabIndex = -1;
    // Not `hidden`: browsers print nothing of a frame that is not laid out.
    frame.className = "fixed bottom-0 right-0 size-0 border-0";
    frame.srcdoc = html;
    frame.onload = () => {
      const page = frame.contentWindow;
      if (page === null) {
        frame.remove();
        reject(new Error("the page to print was not loaded"));
        return;
      }
      page.addEventListener("afterprint", () => frame.remove());
      page.print();
      resolve();
    };
    document.body.appendChild(frame);
  });
}
