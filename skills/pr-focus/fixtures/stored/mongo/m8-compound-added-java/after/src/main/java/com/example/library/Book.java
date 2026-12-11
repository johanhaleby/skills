package com.example.library;

import org.springframework.data.annotation.Id;
import org.springframework.data.annotation.Transient;
import org.springframework.data.annotation.TypeAlias;
import org.springframework.data.annotation.Version;
import org.springframework.data.mongodb.core.index.CompoundIndex;
import org.springframework.data.mongodb.core.index.CompoundIndexes;
import org.springframework.data.mongodb.core.index.Indexed;
import org.springframework.data.mongodb.core.mapping.Document;
import org.springframework.data.mongodb.core.mapping.Field;
import org.springframework.lang.NonNull;
import org.springframework.lang.Nullable;

@CompoundIndexes({@CompoundIndex(name = "isbn_branch", def = "{'isbn': 1, 'branch': 1}", unique = true)})
@Document("books")
public class Book {
    @Id private String id;
    private String isbn;
    private String branch;
}
