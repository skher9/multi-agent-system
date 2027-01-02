import { cleanup, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const auth = vi.hoisted(() => ({ requestPasswordReset: vi.fn(), resetPassword: vi.fn() }));
const router = vi.hoisted(() => ({ push: vi.fn() }));
const search = vi.hoisted(() => ({ params: new URLSearchParams("token=t1") }));
vi.mock("@/lib/auth-client", () => ({ authClient: auth }));
vi.mock("next/navigation", () => ({
  useRouter: () => router,
  useSearchParams: () => search.params,
}));

import { ForgotPasswordForm } from "@/app/forgot-password/forgot-password-form";
import { ResetPasswordForm } from "@/app/reset-password/reset-password-form";

beforeEach(() => vi.clearAllMocks());
afterEach(cleanup);

describe("ForgotPasswordForm", () => {
  it("says a link is on its way", async () => {
    auth.requestPasswordReset.mockResolvedValue({ error: null });
    render(<ForgotPasswordForm />);
    const user = userEvent.setup();
    await user.type(screen.getByLabelText("Email"), "ada@example.com");
    await user.click(screen.getByRole("button", { name: "Send reset link" }));
    expect(await screen.findByRole("heading", { name: "Check your email" })).toBeTruthy();
    expect(auth.requestPasswordReset).toHaveBeenCalledWith({
      email: "ada@example.com",
      redirectTo: "/reset-password",
    });
  });

  it("keeps the email typed in when sending fails", async () => {
    auth.requestPasswordReset.mockResolvedValue({ error: { message: "Too many requests" } });
    render(<ForgotPasswordForm />);
    const user = userEvent.setup();
    await user.type(screen.getByLabelText("Email"), "ada@example.com");
    await user.click(screen.getByRole("button", { name: "Send reset link" }));
    expect(await screen.findByText("Too many requests")).toBeTruthy();
    expect(screen.getByLabelText<HTMLInputElement>("Email").value).toBe("ada@example.com");
  });
});

describe("ResetPasswordForm", () => {
  async function type(password: string, again: string) {
    const user = userEvent.setup();
    await user.type(screen.getByLabelText("New password"), password);
    await user.type(screen.getByLabelText("Type it again"), again);
    await user.click(screen.getByRole("button", { name: "Save password" }));
  }

  it("catches two different passwords before asking the server", async () => {
    render(<ResetPasswordForm />);
    await type("correct horse battery", "correct horse batteries");
    expect(await screen.findByText("The two passwords don't match.")).toBeTruthy();
    expect(auth.resetPassword).not.toHaveBeenCalled();
  });

  it("saves the password and goes to log in", async () => {
    auth.resetPassword.mockResolvedValue({ error: null });
    render(<ResetPasswordForm />);
    await type("correct horse battery", "correct horse battery");
    expect(auth.resetPassword).toHaveBeenCalledWith({
      newPassword: "correct horse battery",
      token: "t1",
    });
    expect(router.push).toHaveBeenCalledWith("/login");
  });
});
