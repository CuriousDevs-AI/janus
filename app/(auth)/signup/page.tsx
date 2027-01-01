"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { zodResolver } from "@hookform/resolvers/zod";
import { useForm } from "react-hook-form";
import { z } from "zod";
import { api, message } from "@/lib/api/client";
import { toast } from "sonner";
import { ArrowRight } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { PasswordInput } from "@/components/ui/password-input";
import { afterSignIn } from "@/lib/auth/after-sign-in";
import { rememberVerificationSent } from "@/components/auth/verify-waiting";

const schema = z.object({
  name: z.string().trim().min(2, "Enter your full name"),
  username: z.string().trim().toLowerCase().regex(/^[a-z0-9._]{3,30}$/, "3 to 30 letters, numbers, dots or underscores"),
  email: z.string().trim().email("Enter a valid email"),
  password: z.string().min(8, "At least 8 characters"),
  confirm: z.string(),
}).refine((values) => values.password === values.confirm, { path: ["confirm"], message: "The passwords do not match" });
type FormValues = z.infer<typeof schema>;

export default function SignupPage() {
  const router = useRouter();
  const {
    register,
    handleSubmit,
    formState: { errors, isSubmitting },
  } = useForm<FormValues>({ resolver: zodResolver(schema) });

  async function onSubmit(values: FormValues) {
    try {
      await api("/auth/signup", {
        method: "POST",
        body: JSON.stringify({
          name: values.name,
          username: values.username,
          email: values.email,
          password: values.password,
        }),
      });
      rememberVerificationSent(values.email);
      // Signed in with what was just typed, so nobody types it twice.
      try {
        await api("/auth/login", {
          method: "POST",
          body: JSON.stringify({ email: values.email, password: values.password }),
        });
      } catch {
        toast.success("Account created. Sign in to carry on.");
        router.replace("/login");
        return;
      }
      toast.success("Account created. Check your email to verify it.");
      await afterSignIn((href) => router.replace(href));
    } catch (error) {
      const msg = message(error);
      if (msg.includes("Unable to create") || msg.includes("account_unavailable")) {
        toast.error("This email or username is already registered. Try signing in instead.");
      } else {
        toast.error(msg);
      }
    }
  }

  return (
    <div className="flex flex-col gap-6 border border-border bg-surface p-6 shadow-sm sm:p-8">
      <div className="flex flex-col gap-1.5">
        <h1 className="text-[24px] font-semibold tracking-tight text-foreground">
          Create your account
        </h1>
        <p className="text-[13px] text-muted-foreground">
          Set up Janus for your team in a few minutes.
        </p>
      </div>

      <form onSubmit={handleSubmit(onSubmit)} className="flex flex-col gap-4">
        <div className="flex flex-col gap-1.5">
          <Label htmlFor="name">Full name</Label>
          <Input id="name" placeholder="Your full name" {...register("name")} />
          {errors.name && (
            <p className="text-[11px] text-danger">{errors.name.message}</p>
          )}
        </div>
        <div className="flex flex-col gap-1.5">
          <Label htmlFor="username">Username</Label>
          <Input id="username" autoComplete="username" placeholder="pankaj.n" {...register("username")} />
          {errors.username && (
            <p className="text-[11px] text-danger">{errors.username.message}</p>
          )}
        </div>
        <div className="flex flex-col gap-1.5">
          <Label htmlFor="email">Email</Label>
          <Input
            id="email"
            type="email"
            placeholder="you@company.com"
            {...register("email")}
          />
          {errors.email && (
            <p className="text-[11px] text-danger">{errors.email.message}</p>
          )}
        </div>
        <div className="flex flex-col gap-1.5">
          <Label htmlFor="password">Password</Label>
          <PasswordInput
            id="password"
            autoComplete="new-password"
            placeholder="At least 8 characters"
            {...register("password")}
          />
          {errors.password && (
            <p className="text-[11px] text-danger">{errors.password.message}</p>
          )}
        </div>
        <div className="flex flex-col gap-1.5">
          <Label htmlFor="confirm">Confirm password</Label>
          <PasswordInput
            id="confirm"
            autoComplete="new-password"
            placeholder="Type it again"
            {...register("confirm")}
          />
          {errors.confirm && (
            <p className="text-[11px] text-danger">{errors.confirm.message}</p>
          )}
        </div>

        <Button type="submit" className="mt-1 w-full" disabled={isSubmitting}>
          Create account
          <ArrowRight className="size-3.5" />
        </Button>
      </form>

      <p className="text-center text-[12px] text-muted-foreground">
        Already have an account?{" "}
        <Link href="/login" className="text-accent hover:underline">
          Sign in
        </Link>
      </p>
    </div>
  );
}
