-- Production hardening for BudasAI Supabase DB
-- Run this in Supabase SQL Editor (or via migration runner with write access)

-- 1) Remove insecure/overly broad write policies
DROP POLICY IF EXISTS "Allow insert from backend" ON public.blogs;
DROP POLICY IF EXISTS "Allow update from backend" ON public.blogs;
DROP POLICY IF EXISTS "Allow insert from backend" ON public.stories;
DROP POLICY IF EXISTS "Allow update from backend" ON public.stories;
DROP POLICY IF EXISTS "Admin can manage user profiles" ON public.user_profiles;

-- 3) Recreate policies with safer scopes and better auth call patterns
DROP POLICY IF EXISTS "Authenticated users can manage pricing plans" ON public.pricing_plans;
CREATE POLICY "Authenticated users can manage pricing plans"
ON public.pricing_plans
FOR ALL
TO authenticated
USING ((SELECT auth.uid()) IS NOT NULL)
WITH CHECK ((SELECT auth.uid()) IS NOT NULL);

DROP POLICY IF EXISTS "Users can read own profile" ON public.user_profiles;
CREATE POLICY "Users can read own profile"
ON public.user_profiles
FOR SELECT
TO authenticated
USING (((SELECT auth.uid()) = auth_user_id));

DROP POLICY IF EXISTS "Users can update own profile" ON public.user_profiles;
CREATE POLICY "Users can update own profile"
ON public.user_profiles
FOR UPDATE
TO authenticated
USING (((SELECT auth.uid()) = auth_user_id))
WITH CHECK (((SELECT auth.uid()) = auth_user_id));

DROP POLICY IF EXISTS "Users can read own billing records" ON public.billing_records;
CREATE POLICY "Users can read own billing records"
ON public.billing_records
FOR SELECT
TO authenticated
USING (((SELECT auth.uid())::text = (user_id)::text));

-- 4) Leads policy (RLS already enabled, add explicit policy)
DROP POLICY IF EXISTS "Public can submit leads" ON public.leads;
CREATE POLICY "Public can submit leads"
ON public.leads
FOR INSERT
TO anon, authenticated
WITH CHECK (
  email IS NOT NULL
  AND position('@' in email) > 1
  AND coalesce(length(name), 0) > 0
);

-- 4b) Service inquiries policy for the agency contact flow
DROP POLICY IF EXISTS "Public can submit service inquiries" ON public.service_inquiries;
CREATE POLICY "Public can submit service inquiries"
ON public.service_inquiries
FOR INSERT
TO anon, authenticated
WITH CHECK (
  email IS NOT NULL
  AND position('@' in email) > 1
  AND coalesce(length(name), 0) > 0
  AND coalesce(length(service_needed), 0) > 0
);

-- 5) Add missing indexes for performance
