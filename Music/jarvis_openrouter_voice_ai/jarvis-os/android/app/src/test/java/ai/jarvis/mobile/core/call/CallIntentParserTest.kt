package ai.jarvis.mobile.core.call

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class CallIntentParserTest {

    @Test
    fun `call with a purpose splits contact and purpose`() {
        val intent = CallIntentParser.parse("call mom and speak about today's schedule")
        assertEquals("mom", intent?.contactQuery)
        assertEquals("today's schedule", intent?.purpose)
    }

    @Test
    fun `polite call command keeps the full contact name`() {
        val intent = CallIntentParser.parse("Can you call Asha Rao about the Friday review?")
        assertEquals("Asha Rao", intent?.contactQuery)
        assertEquals("the Friday review", intent?.purpose)
    }

    @Test
    fun `call without a purpose is still a call command`() {
        val intent = CallIntentParser.parse("please call Ravi")
        assertEquals("Ravi", intent?.contactQuery)
        assertTrue(intent?.purpose.isNullOrBlank())
    }

    @Test
    fun `purpose connector to discuss is stripped`() {
        val intent = CallIntentParser.parse("call Ravi to discuss the budget")
        assertEquals("Ravi", intent?.contactQuery)
        assertEquals("the budget", intent?.purpose)
    }

    @Test
    fun `phone numbers become dialer intents`() {
        val intent = CallIntentParser.parse("dial +91 98765 43210")
        assertEquals("+919876543210", intent?.phone)
        assertTrue(intent?.contactQuery.isNullOrBlank())
    }

    @Test
    fun `small talk that merely contains call is ignored`() {
        assertNull(CallIntentParser.parse("call me back later"))
        assertNull(CallIntentParser.parse("what does call mean?"))
    }

    @Test
    fun `telugu call command is parsed`() {
        val intent = CallIntentParser.parse("అమ్మకి కాల్ చేయి")
        assertTrue(intent?.hasTarget == true)
        assertTrue(intent?.contactQuery?.contains("అమ్మ") == true)
    }

    @Test
    fun `exact name wins over substring matches`() {
        val contacts = listOf(
            ai.jarvis.mobile.core.network.CallContact(id = "1", name = "Ravi Kumar"),
            ai.jarvis.mobile.core.network.CallContact(id = "2", name = "Ravi"),
        )
        val matches = CallIntentParser.bestMatches("Ravi", contacts) { it.name }
        assertEquals(listOf("2"), matches.map { it.id })
    }
}
