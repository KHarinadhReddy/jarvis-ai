package ai.jarvis.mobile.core.call

import java.util.Locale

/**
 * One deterministic call command shared by Chat, Calls, the dashboard voice
 * button, and anywhere else that can hand text to the app.
 *
 * Examples:
 *  - call mom
 *  - call mom and speak about today's schedule
 *  - can you call Asha Rao about the Friday review
 *  - dial +91 98765 43210
 */
data class CallIntent(
    val contactQuery: String = "",
    val phone: String = "",
    val purpose: String = "",
    val raw: String = "",
) {
    val hasTarget: Boolean get() = contactQuery.isNotBlank() || phone.isNotBlank()
}

object CallIntentParser {

    private val COMMAND = Regex(
        """^\s*(?:(?:hey|ok|okay|now)\s+)?(?:jarvis[\s,]+)?(?:(?:please|can you|could you|would you|will you)\s+)*(?:call|dial|ring|phone)\s+(.+)$""",
        RegexOption.IGNORE_CASE,
    )
    private val TELUGU_COMMAND = Regex(
        """^\s*(?:(?:జార్విస్|దయచేసి)[\s,]+)?(.+?)\s*(?:కి|కు)?\s*కాల్\s*చేయ(?:ి|ండి)\s*(.*)$""",
    )
    private val TARGET_SPLIT = Regex(
        """\s+(?:and\s+)?(?:about|regarding|re|to\s+discuss|to\s+talk|to\s+speak|to\s+ask|to\s+tell|and\s+(?:speak|talk|discuss|ask|tell|say))\b""",
        RegexOption.IGNORE_CASE,
    )
    private val PURPOSE_PREFIX = Regex(
        """^\s*(?:and\s+)?(?:(?:speak|talk|discuss|ask|tell|say|chat)\s*(?:to\s+|with\s+)?(?:them\s+|him\s+|her\s+)?)?(?:about|regarding|on|for|that)\s+""",
        RegexOption.IGNORE_CASE,
    )
    private val PHONE = Regex("""^\+?\d[\d\s().-]{4,}\d$""")
    private val PHONE_IN_TEXT = Regex("""(?:\+?\d[\d\s().-]{5,}\d)""")
    private val TARGET_PREFIX = Regex("""^(?:my|our)\s+""", RegexOption.IGNORE_CASE)
    private val IGNORED_TARGETS = setOf(
        "me", "you", "us", "back", "later", "again", "now", "someone", "anyone", "them",
    )

    fun parse(text: String): CallIntent? {
        val raw = text.trim()
        if (raw.isEmpty() || raw.length > 260) return null

        val command = COMMAND.find(raw)
        if (command != null) {
            return fromBody(command.groupValues[1].trim(), raw)
        }
        val telugu = TELUGU_COMMAND.find(raw)
        if (telugu != null) {
            val body = telugu.groupValues[1].trim()
            val rest = telugu.groupValues[2].trim()
            return fromBody(if (rest.isNotBlank()) "$body about $rest" else body, raw)
        }
        return null
    }

    private fun fromBody(body: String, raw: String): CallIntent? {
        if (body.isBlank()) return null

        val phone = PHONE_IN_TEXT.find(body)?.value?.trim()
        if (phone != null && body.startsWith(phone)) {
            val rest = body.substring(phone.length).trim()
            return CallIntent(
                phone = cleanPhone(phone),
                purpose = cleanPurpose(rest),
                raw = raw,
            )
        }
        if (PHONE.matches(body)) {
            return CallIntent(phone = cleanPhone(body), raw = raw)
        }

        val split = TARGET_SPLIT.find(body)
        val rawTarget = if (split == null) body else body.substring(0, split.range.first)
        val rawPurpose = if (split == null) "" else body.substring(split.range.last + 1)
        val target = rawTarget
            .trim()
            .replace(TARGET_PREFIX, "")
            .trim(' ', ',', '.', '!', '?')
        if (target.isBlank()) return null
        val normalized = normalizeName(target)
        if (normalized in IGNORED_TARGETS) return null
        if (normalized.split(' ').firstOrNull() in IGNORED_TARGETS) return null
        if (target.split(Regex("\\s+")).size > 5) return null

        return CallIntent(
            contactQuery = target,
            purpose = cleanPurpose(rawPurpose),
            raw = raw,
        )
    }

    private fun cleanPurpose(text: String): String {
        var value = text.trim().trim(' ', ',', '.', '!', '?')
        // Strip a leading connector only once; the rest is the real purpose.
        value = value.replace(PURPOSE_PREFIX, "").trim()
        return value.take(300)
    }

    private fun cleanPhone(value: String): String {
        val cleaned = value.trim().filter { it.isDigit() || it == '+' }
        return if (cleaned.count { it.isDigit() } >= 5) cleaned else ""
    }

    /**
     * Deterministic name score. Exact names win over token matches, which win
     * over substring matches. No confidence number is exposed to the user.
     */
    fun matchScore(query: String, name: String): Int {
        val needle = normalizeName(query)
        val candidate = normalizeName(name)
        if (needle.isBlank() || candidate.isBlank()) return 0
        if (needle == candidate) return 100
        val needleTokens = needle.split(' ').filter { it.length >= 2 }.toSet()
        val candidateTokens = candidate.split(' ').filter { it.length >= 2 }.toSet()
        if (needleTokens.any { it in candidateTokens }) return 80
        if (candidate.contains(needle) || needle.contains(candidate)) return 60
        return 0
    }

    fun <T> bestMatches(query: String, items: List<T>, name: (T) -> String): List<T> {
        if (normalizeName(query).isBlank()) return emptyList()
        val scored = items
            .map { it to matchScore(query, name(it)) }
            .filter { it.second > 0 }
        val best = scored.maxOfOrNull { it.second } ?: return emptyList()
        return scored.filter { it.second == best }.map { it.first }
    }

    fun normalizeName(text: String): String = text
        .trim()
        .lowercase(Locale.US)
        .replace(Regex("[^\\p{L}\\p{N} ]"), " ")
        .replace(Regex("\\s+"), " ")
        .trim()
}
