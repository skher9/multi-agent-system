import { cleanup, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const auth = vi.hoisted(() => ({
  signUp: { email: vi.fn() },
  signIn: { email: vi.fn(), social: vi.fn() },
}));
const router = vi.hoisted(() => ({ push: vi.fn(), refresh: vi.fn() }));
const clearApiToken = vi.hoisted(() => vi.fn());

vi.mock("@/lib/auth-client", () => ({ authClient: auth }));
vi.mock("@/lib/api/client", () => ({ clearApiToken }));
vi.mock("next/navigation", () => ({ useRouter: () => router }));

import { AuthForm } from "@/components/auth-form";

beforeEach(() => {
  vi.clearAllMocks();
  window.history.replaceState(null, "", "/login");
});
afterEach(cleanup);

async function fillAndSubmit(button: string, name?: string) {
  const user = userEvent.setup();
  if (name) await user.type(screen.getByLabelText("Name"), name);
  await user.type(screen.getByLabelText("Email"), "ada@example.com");
  await user.type(screen.getByLabelText(/Password/), "correct horse battery");
  await user.click(screen.getByRole("button", { name: button }));
}

describe("AuthForm", () => {
  it("logs in, clears the old API token, and opens the runs", async () => {
    auth.signIn.email.mockResolvedValue({ error: null });
    render(<AuthForm mode="login" providers={[]} />);
    await fillAndSubmit("Log in");
    expect(auth.signIn.email).toHaveBeenCalledWith({
      email: "ada@example.com",
      password: "correct horse battery",
      callbackURL: "/runs",
    });
    expect(clearApiToken).toHaveBeenCalled();
    expect(router.push).toHaveBeenCalledWith("/runs");
  });

  it("asks to confirm the email when the login is not verified yet", async () => {
    auth.signIn.email.mockResolvedValue({ error: { code: "EMAIL_NOT_VERIFIED", message: "x" } });
    render(<AuthForm mode="login" providers={[]} />);
    await fillAndSubmit("Log in");
    expect(screen.getByRole("heading", { name: "Check your email" })).toBeTruthy();
    expect(screen.getByText("ada@example.com")).toBeTruthy();
    expect(router.push).not.toHaveBeenCalled();
  });

  it("shows the error and stays on the form when the login fails", async () => {
    auth.signIn.email.mockResolvedValue({ error: { message: "Invalid email or password" } });
    render(<AuthForm mode="login" providers={[]} />);
    await fillAndSubmit("Log in");
    expect(screen.getByText("Invalid email or password")).toBeTruthy();
    expect(screen.getByRole("button", { name: "Log in" })).toHaveProperty("disabled", false);
    expect(router.push).not.toHaveBeenCalled();
  });

  it("disables the button while the request is pending", async () => {
    let finish: (value: { error: null }) => void = () => {};
    auth.signIn.email.mockReturnValue(new Promise((resolve) => (finish = resolve)));
    render(<AuthForm mode="login" providers={[]} />);
    await fillAndSubmit("Log in");
    expect(screen.getByRole("button", { name: "Please wait…" })).toHaveProperty("disabled", true);
    finish({ error: null });
    await screen.findByRole("button", { name: "Log in" });
  });

  it("sends a confirm link after sign-up, with no session yet", async () => {
    auth.signUp.email.mockResolvedValue({ error: null });
    render(<AuthForm mode="signup" providers={[]} />);
    await fillAndSubmit("Sign up", "Ada");
    expect(auth.signUp.email).toHaveBeenCalledWith(expect.objectContaining({ name: "Ada" }));
    expect(screen.getByRole("heading", { name: "Check your email" })).toBeTruthy();
    expect(router.push).not.toHaveBeenCalled();
  });

  it("keeps the email but not the password when the login fails", async () => {
    auth.signIn.email.mockResolvedValue({ error: { message: "Invalid email or password" } });
    render(<AuthForm mode="login" providers={[]} />);
    await fillAndSubmit("Log in");
    await screen.findByText("Invalid email or password");
    expect(screen.getByLabelText<HTMLInputElement>("Email").value).toBe("ada@example.com");
    expect(screen.getByLabelText<HTMLInputElement>("Password").value).toBe("");
  });

  it("goes back to the page that needed the login", async () => {
    window.history.replaceState(null, "", "/login?next=%2Fruns%2FKAN-2%3Fproject%3D7");
    auth.signIn.email.mockResolvedValue({ error: null });
    render(<AuthForm mode="login" providers={[]} />);
    await fillAndSubmit("Log in");
    expect(auth.signIn.email).toHaveBeenCalledWith(
      expect.objectContaining({ callbackURL: "/runs/KAN-2?project=7" }),
    );
    expect(router.push).toHaveBeenCalledWith("/runs/KAN-2?project=7");
  });

  it("ignores a next page on another site", async () => {
    window.history.replaceState(null, "", "/login?next=%2F%2Fevil.com");
    auth.signIn.email.mockResolvedValue({ error: null });
    render(<AuthForm mode="login" providers={[]} />);
    await fillAndSubmit("Log in");
    expect(router.push).toHaveBeenCalledWith("/runs");
  });

  it("keeps the forgot-password link out of the password's name", () => {
    render(<AuthForm mode="login" providers={[]} />);
    expect(screen.getByLabelText("Password")).toBeTruthy(); // exact: nothing else in the label
    expect(screen.getByRole("link", { name: "Forgot password?" })).toBeTruthy();
  });

  it("says how long a new password must be", () => {
    render(<AuthForm mode="signup" providers={[]} />);
    expect(screen.getByLabelText("Password").getAttribute("aria-describedby")).toBeTruthy();
    expect(screen.getByLabelText("Password").getAttribute("minLength")).toBe("10");
    expect(
      document.getElementById(screen.getByLabelText("Password").getAttribute("aria-describedby")!)
        ?.textContent,
    ).toBe("At least 10 characters.");
  });

  it("shows a social provider's error", async () => {
    auth.signIn.social.mockResolvedValue({ error: { message: "GitHub is down" } });
    render(<AuthForm mode="login" providers={["github"]} />);
    await userEvent.setup().click(screen.getByRole("button", { name: "Continue with GitHub" }));
    expect(auth.signIn.social).toHaveBeenCalledWith({ provider: "github", callbackURL: "/runs" });
    expect(screen.getByText("GitHub is down")).toBeTruthy();
  });
});
