import React, { useEffect, useState } from 'react'
import {
  Building2,
  ExternalLink,
  Globe,
  Loader2,
  MapPin,
  Search,
} from 'lucide-react'

function isSafeWebUrl(value) {
  try {
    const url = new URL(value)

    return (
      ['http:', 'https:'].includes(url.protocol) &&
      !url.username &&
      !url.password
    )
  } catch {
    return false
  }
}

export default function HospitalFinder({
  departments = [],
  location = '',
  onLocationChange,
  hospitals = [],
  onHospitalsChange,
  notice = '',
  onNoticeChange,
}) {
  const [department, setDepartment] = useState('')
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState('')

  useEffect(() => {
    if (!department && departments.length > 0) {
      setDepartment(departments[0])
    }
  }, [department, departments])

  function clearResults() {
    setError('')
    onHospitalsChange([])
    onNoticeChange('')
  }

  function handleDepartmentChange(value) {
    if (loading) return

    setDepartment(value)
    clearResults()
  }

  function handleRegionChange(event) {
    if (loading) return

    onLocationChange(event.target.value)
    clearResults()
  }

  async function runSearch() {
    if (loading) return

    const selected = department.trim()
    const region = location.trim()

    if (!selected) {
      setError('먼저 진료과를 입력해 주세요.')
      return
    }

    if (!region) {
      setError('검색할 지역명을 입력해 주세요.')
      return
    }

    setLoading(true)
    clearResults()

    try {
      const payload = {
        departments: [selected],
        location: region,
      }

      const response = await fetch('/api/hospitals', {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
        },
        body: JSON.stringify(payload),
      })

      const data = await response.json().catch(
        () => ({})
      )

      if (!response.ok) {
        throw new Error(
          typeof data.detail === 'string'
            ? data.detail
            : '병원 검색에 실패했습니다.'
        )
      }

      onHospitalsChange(
        Array.isArray(data.hospitals)
          ? data.hospitals
          : []
      )

      onNoticeChange(data.notice || '')

    } catch (err) {
      onHospitalsChange([])
      onNoticeChange('')

      setError(
        err.message ||
        '병원 검색 중 오류가 발생했습니다.'
      )

    } finally {
      setLoading(false)
    }
  }

  return (
    <div className="space-y-3">

      {/* 검색 조건 */}
      <div className="rounded-xl border border-slate-200 bg-slate-50 p-3 space-y-3">

        {/* 진료과 선택 */}
        <div>
          <div className="mb-1.5 flex items-center gap-1.5 text-xs font-bold text-slate-700">
            <Building2 className="h-3.5 w-3.5 text-sky-700" />
            진료과 선택
          </div>

          {departments.length > 0 && (
            <div className="mb-2 flex flex-wrap gap-1.5">

              {departments.map((item, index) => (
                <button
                  key={`${item}-${index}`}
                  type="button"
                  disabled={loading}
                  onClick={() =>
                    handleDepartmentChange(item)
                  }
                  className={`rounded-md border px-2 py-1 text-[11px] disabled:opacity-50 ${
                    department === item
                      ? 'border-sky-500 bg-sky-100 text-sky-800'
                      : 'border-slate-200 bg-white text-slate-600'
                  }`}
                >
                  {item}
                </button>
              ))}

            </div>
          )}

          <input
            type="text"
            value={department}
            disabled={loading}
            onChange={(event) =>
              handleDepartmentChange(
                event.target.value
              )
            }
            maxLength={40}
            placeholder="예: 내과, 정형외과, 피부과"
            className="w-full rounded-lg border border-slate-200 bg-white px-3 py-2 text-xs outline-none focus:border-sky-500 disabled:opacity-50"
          />

          <p className="mt-1 text-[11px] leading-relaxed text-slate-500">
            분석에서 추천된 진료과를 선택하거나
            직접 입력할 수 있습니다.
          </p>
        </div>

        {/* 지역명 입력 */}
        <div>
          <div className="mb-1.5 flex items-center gap-1.5 text-xs font-bold text-slate-700">
            <MapPin className="h-3.5 w-3.5 text-sky-700" />
            검색 지역
          </div>

          <form
            onSubmit={(event) => {
              event.preventDefault()
              void runSearch()
            }}
            className="space-y-2"
          >

            <input
              type="text"
              value={location}
              disabled={loading}
              onChange={handleRegionChange}
              maxLength={70}
              placeholder="예: 서울 종로구, 수원 영통구"
              className="w-full rounded-lg border border-slate-200 bg-white px-3 py-2 text-xs outline-none focus:border-sky-500 disabled:opacity-50"
            />

            <p className="text-[11px] leading-relaxed text-slate-500">
              시·군·구 또는 동 이름을 입력해 주세요.
              상세 주소나 개인정보는 입력하지 마세요.
            </p>

            {department.trim() && location.trim() && (
              <div className="rounded-lg border border-slate-200 bg-white p-2.5">

                <div className="mb-1 flex items-center gap-1 text-[10px] font-semibold text-slate-500">
                  <Globe className="h-3 w-3" />
                  인터넷 검색어
                </div>

                <p className="break-words text-xs font-medium text-slate-700">
                  {location.trim()} {department.trim()} 병원 의원
                </p>

              </div>
            )}

            <button
              type="submit"
              disabled={
                loading ||
                !department.trim() ||
                !location.trim()
              }
              className="flex w-full items-center justify-center gap-1.5 rounded-lg bg-sky-700 px-3 py-2.5 text-xs font-semibold text-white hover:bg-sky-800 disabled:cursor-not-allowed disabled:opacity-50"
            >
              {loading ? (
                <Loader2 className="h-3.5 w-3.5 animate-spin" />
              ) : (
                <Search className="h-3.5 w-3.5" />
              )}

              {loading
                ? '인터넷 검색 중...'
                : '병원 검색'}
            </button>

          </form>
        </div>

        {/* 검색 제공자 안내 */}
        <div className="flex items-start gap-1.5 rounded-lg border border-sky-100 bg-sky-50 p-2.5">

          <Globe className="mt-0.5 h-3.5 w-3.5 shrink-0 text-sky-700" />

          <p className="text-[11px] leading-relaxed text-sky-800">
            DuckDuckGo 인터넷 검색을 이용합니다.
            거리순 정렬과 검색 반경은 제공하지 않습니다.
          </p>

        </div>

      </div>

      {/* 오류 안내 */}
      {error && (
        <p
          role="alert"
          className="rounded-lg border border-rose-200 bg-rose-50 p-2.5 text-xs text-rose-700"
        >
          {error}
        </p>
      )}

      {/* 검색 결과 안내 */}
      {notice && (
        <p className="rounded-lg bg-slate-100 p-2.5 text-[11px] leading-relaxed text-slate-600">
          {notice}
        </p>
      )}

      {/* 검색 중 */}
      {loading && (
        <div className="flex items-center justify-center gap-2 py-6 text-xs text-sky-700">

          <Loader2 className="h-4 w-4 animate-spin" />

          병원 관련 정보를 검색하고 있습니다...

        </div>
      )}

      {/* 검색 결과 */}
      {!loading && hospitals.length > 0 && (
        <div className="space-y-2.5">

          <div className="flex items-center justify-between">

            <span className="text-xs font-bold text-slate-800">
              검색 결과 {hospitals.length}건
            </span>

            <span className="flex items-center gap-1 text-[10px] text-slate-500">
              <Globe className="h-3 w-3" />
              DuckDuckGo
            </span>

          </div>

          {hospitals.map((hospital, index) => {
            const safeUrl = isSafeWebUrl(
              hospital.url
            )

            return (
              <div
                key={hospital.id || index}
                className="space-y-2 rounded-xl border border-slate-200 bg-white p-3"
              >

                {/* 검색 결과 제목 */}
                <div className="flex items-start gap-2">

                  <Building2 className="mt-0.5 h-4 w-4 shrink-0 text-sky-700" />

                  <div className="min-w-0 flex-1">

                    <div className="break-words text-xs font-bold leading-relaxed text-slate-900">
                      {hospital.title ||
                        hospital.name ||
                        '병원 관련 검색 결과'}
                    </div>

                    {hospital.domain && (
                      <p className="mt-1 break-all text-[10px] text-slate-400">
                        {hospital.domain}
                      </p>
                    )}

                  </div>

                </div>

                {/* 검색 진료과 */}
                <div className="text-[11px] text-sky-700">
                  검색 기준: {hospital.department}
                </div>

                {/* 검색 결과 요약 */}
                {hospital.snippet && (
                  <p className="break-words text-[11px] leading-relaxed text-slate-600">
                    {hospital.snippet}
                  </p>
                )}

                {/* 원문 링크 */}
                {safeUrl && (
                  <a
                    href={hospital.url}
                    target="_blank"
                    rel="noopener noreferrer"
                    className="flex items-center justify-center gap-1.5 rounded-lg border border-sky-200 bg-sky-50 px-3 py-2 text-[11px] font-semibold text-sky-800 hover:bg-sky-100"
                  >

                    검색 결과 원문 보기

                    <ExternalLink className="h-3 w-3" />

                  </a>
                )}

              </div>
            )
          })}

          <p className="text-[11px] leading-relaxed text-slate-500">
            검색 결과는 의료기관의 진료과 및
            현재 진료 가능 여부를 보증하지 않습니다.
            방문 전 해당 의료기관에 확인해 주세요.
          </p>

        </div>
      )}

      {/* 초기 상태 */}
      {!loading &&
        hospitals.length === 0 &&
        !error &&
        !notice && (
          <div className="py-5 text-center">

            <Search className="mx-auto mb-2 h-7 w-7 text-slate-300" />

            <p className="text-xs text-slate-500">
              진료과와 지역명을 입력해 병원을 검색해 주세요.
            </p>

          </div>
      )}

    </div>
  )
}