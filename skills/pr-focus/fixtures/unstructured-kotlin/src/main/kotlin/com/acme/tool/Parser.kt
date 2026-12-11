package com.acme.tool

class Parser(private val lexer: Lexer) {
    fun parse(text: String): List<String> = lexer.tokens(text)
}
