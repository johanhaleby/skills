package com.example.library

import org.springframework.data.annotation.Id
import org.springframework.data.annotation.Transient
import org.springframework.data.annotation.TypeAlias
import org.springframework.data.annotation.Version
import org.springframework.data.mongodb.core.index.CompoundIndex
import org.springframework.data.mongodb.core.index.CompoundIndexes
import org.springframework.data.mongodb.core.index.Indexed
import org.springframework.data.mongodb.core.mapping.Document
import org.springframework.data.mongodb.core.mapping.Field

// Reordered


@Document("members")
data class Member(@Id val id: String, val name: String)

enum class Grade { MINT, WORN }

@Document("books")
data class Book(@Id val id: String, @Indexed(unique = true) val isbn: String, val grade: Grade)
