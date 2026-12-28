// @vitest-environment jsdom
import "@testing-library/jest-dom/vitest";
import { setTimeZone, type FieldDef } from "@justerp/engine";
import { act, fireEvent, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { AttachmentWidget, ImageWidget, type AttachmentRef } from "./AttachmentWidget.js";

// jsdom has no object URLs; local previews only need a stable stand-in.
URL.createObjectURL = vi.fn(() => "blob:mock");

function def(overrides: Partial<FieldDef> = {}): FieldDef {
  return { name: "files", type: "attachment", label: "Files", ...overrides };
}

describe("AttachmentWidget", () => {
  it("keeps picked files local and removes them", async () => {
    const onChange = vi.fn();
    const user = userEvent.setup();
    render(<AttachmentWidget def={def()} value={[]} onChange={onChange} />);
    const file = new File(["hello"], "hello.txt", { type: "text/plain" });
    await user.upload(screen.getByLabelText(/Choose files/), file);
    expect(onChange).toHaveBeenLastCalledWith([
      expect.objectContaining({ name: "hello.txt", url: "blob:mock" }),
    ]);
    const { rerender } = render(
      <AttachmentWidget
        def={def()}
        value={[{ name: "hello.txt", url: "blob:mock", size: 5 }]}
        onChange={onChange}
      />,
    );
    expect(screen.getByText("hello.txt")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Remove hello.txt" }));
    expect(onChange).toHaveBeenLastCalledWith([]);
    rerender(<AttachmentWidget def={def()} value={[]} onChange={onChange} />);
  });

  it("accepts dropped files as a shortcut for the file input", () => {
    const onChange = vi.fn();
    render(<AttachmentWidget def={def()} value={[]} onChange={onChange} />);
    const zone = screen.getByText(/drop them here/).closest("div");
    if (zone === null) throw new Error("dropzone not found");
    const file = new File(["data"], "drop.pdf", { type: "application/pdf" });
    fireEvent.drop(zone, { dataTransfer: { files: [file] } });
    expect(onChange).toHaveBeenLastCalledWith([expect.objectContaining({ name: "drop.pdf" })]);
  });

  it("uploads through onUpload when provided and previews images", async () => {
    const stored: AttachmentRef = {
      name: "scan.png",
      url: "https://cdn.example/scan.png",
      size: 12,
      type: "image/png",
    };
    const onUpload = vi.fn(async () => stored);
    const onChange = vi.fn();
    const user = userEvent.setup();
    render(<AttachmentWidget def={def()} value={[]} onChange={onChange} onUpload={onUpload} />);
    await user.upload(
      screen.getByLabelText(/Choose files/),
      new File(["x"], "scan.png", { type: "image/png" }),
    );
    expect(onUpload).toHaveBeenCalledTimes(1);
    expect(onChange).toHaveBeenLastCalledWith([stored]);
  });

  it("links stored files for download and shows size with date", () => {
    const onChange = vi.fn();
    render(
      <AttachmentWidget
        def={def()}
        value={[
          {
            id: "0193d5a0-0000-7000-8000-000000000001",
            name: "report.pdf",
            url: "https://files.example/report.pdf?sig=abc",
            size: 2048,
            type: "application/pdf",
            attachedAt: "2026-10-26T10:00:00+00:00",
          },
        ]}
        onChange={onChange}
      />,
    );
    // Stored files download under their own name; the list shows size and date.
    const link = screen.getByRole("link", { name: "Download report.pdf" });
    expect(link).toHaveAttribute("href", "https://files.example/report.pdf?sig=abc");
    expect(link).toHaveAttribute("download", "report.pdf");
    expect(screen.getByText("(2.0 KB, 2026-10-26)", { exact: false })).toBeInTheDocument();
  });

  it("dates a file by the day it was for the person", () => {
    const file = { name: "a.pdf", attachedAt: "2026-10-26T23:30:00+00:00" };
    render(<AttachmentWidget def={def()} value={[file]} onChange={vi.fn()} />);
    act(() => setTimeZone("Europe/Budapest"));
    expect(screen.getByText("(2026-10-27)", { exact: false })).toBeInTheDocument();
    act(() => setTimeZone("America/New_York"));
    expect(screen.getByText("(2026-10-26)", { exact: false })).toBeInTheDocument();
    act(() => setTimeZone(null));
  });

  it("announces a failed upload and keeps the previous files", async () => {
    const onUpload = vi.fn(async () => {
      throw new Error("boom");
    });
    const onChange = vi.fn();
    const user = userEvent.setup();
    render(<AttachmentWidget def={def()} value={[]} onChange={onChange} onUpload={onUpload} />);
    await user.upload(
      screen.getByLabelText(/Choose files/),
      new File(["x"], "bad.bin", { type: "application/octet-stream" }),
    );
    expect(await screen.findByRole("alert")).toHaveTextContent(/Upload failed/);
    expect(onChange).not.toHaveBeenCalled();
  });

  it("hides the picker when locked and announces errors", () => {
    const onChange = vi.fn();
    render(
      <AttachmentWidget
        def={def()}
        value={[{ name: "a.txt" }]}
        onChange={onChange}
        error="Too big"
        disabled
      />,
    );
    // Locked: no file input, no remove buttons, error still announced.
    expect(screen.queryByLabelText(/Choose files/)).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Remove/ })).not.toBeInTheDocument();
    expect(screen.getByRole("alert")).toHaveTextContent("Too big");
  });
});

describe("ImageWidget", () => {
  it("stores a single image and limits the picker to images", async () => {
    const onChange = vi.fn();
    const user = userEvent.setup();
    render(
      <ImageWidget
        def={{ name: "photo", type: "image", label: "Photo" }}
        value={null}
        onChange={onChange}
      />,
    );
    const input = screen.getByLabelText(/Choose a file/);
    expect(input).toHaveAttribute("accept", "image/*");
    await user.upload(input, new File(["x"], "photo.png", { type: "image/png" }));
    expect(onChange).toHaveBeenLastCalledWith(expect.objectContaining({ name: "photo.png" }));
  });
});
