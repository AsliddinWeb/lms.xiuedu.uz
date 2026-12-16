export interface User {
  id: number
  email: string
  full_name: string
  phone: string | null
  avatar_url: string | null
  is_active: boolean
  is_verified: boolean
  is_2fa_enabled: boolean
  last_login_at: string | null
  tenant_id: number | null
  roles: string[]
  permissions: string[]
  hemis_id?: number | null
  profile?: ProfilePublic | null
  /** HEMIS akademik ma'lumotlari (faqat `/users/me` va admin user detail) */
  academic?: HemisAcademicInfo | null
  created_at?: string
}

export interface HemisCodeName {
  code: string
  name: string | null
}

export interface HemisRefName {
  id: number
  name: string
}

export interface HemisAcademicInfo {
  kind: 'student' | 'employee' | 'none'
  hemis_id: number | null
  hemis_employee_id: number | null
  student_id_number: string | null
  employee_id_number: string | null
  hemis_last_synced_at: string | null
  faculty: HemisRefName | null
  // Talaba
  specialty: HemisRefName | null
  group: HemisRefName | null
  course_level: number | null
  education_form: HemisCodeName | null
  education_type: HemisCodeName | null
  payment_form: HemisCodeName | null
  student_status: HemisCodeName | null
  student_type: HemisCodeName | null
  education_year: string | null
  avg_gpa: number | null
  avg_grade: number | null
  total_credit: number | null
  // Xodim
  department: HemisRefName | null
  staff_position: HemisCodeName | null
  employment_form: HemisCodeName | null
  employment_staff: HemisCodeName | null
  employee_status: HemisCodeName | null
  employee_type: HemisCodeName | null
  year_of_enter: number | null
  contract_number: string | null
  contract_date: string | null
  decree_number: string | null
  decree_date: string | null
  staff_specialty: string | null
}

export interface ProfilePublic {
  pinfl: string | null
  passport_series: string | null
  passport_number: string | null
  birthdate: string | null
  gender: string | null
  nationality: string | null
  address: string | null
  terrain?: string | null
  citizenship?: string | null
  bio: string | null
  language: string
  timezone: string
  notification_preferences: Record<string, boolean>
}

export interface ProfileUpdatePayload {
  full_name?: string
  phone?: string | null
  pinfl?: string | null
  passport_series?: string | null
  passport_number?: string | null
  birthdate?: string | null
  gender?: string | null
  nationality?: string | null
  address?: string | null
  bio?: string | null
  language?: string | null
  timezone?: string | null
}

export interface TokenResponse {
  access_token: string
  refresh_token: string
  token_type: 'bearer'
  expires_in: number
}

export interface LoginPayload {
  email?: string
  phone?: string
  password: string
  totp_code?: string
}

export interface RegisterPayload {
  email: string
  password: string
  full_name: string
  phone?: string
}

export interface ApiError {
  detail: string | { type: string; loc: string[]; msg: string; ctx?: { reason?: string } }[]
  code?: string
}

// --- Phase 1d ---

export interface TwoFactorSetup {
  secret: string
  otpauth_uri: string
  qr_png_base64: string
}

export interface TwoFactorEnableResponse {
  backup_codes: string[]
}
